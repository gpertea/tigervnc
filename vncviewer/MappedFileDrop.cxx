#ifdef HAVE_CONFIG_H
#include <config.h>
#endif

#include "MappedFileDrop.h"
#include "parameters.h"

#ifdef WIN32
#include <windows.h>
#include <winhttp.h>
#include <ole2.h>
#include <shellapi.h>
#include <FL/Fl.H>
#include <FL/Fl_Window.H>
#include <FL/x.H>
#include <FL/fl_ask.H>
#include <FL/fl_utf8.h>
#include <atomic>
#include <cstring>
#include <condition_variable>
#include <fstream>
#include <memory>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace {
struct Mapping { std::wstring source; std::string destination; };
struct Config {
  int port = 0;
  std::string token;
  std::vector<Mapping> mappings;
};

std::wstring wide(const std::string& text)
{
  int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
                                text.data(), text.size(), nullptr, 0);
  if (!count) throw std::runtime_error("Invalid UTF-8 in file drop");
  std::wstring result(count, L'\0');
  MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), text.size(),
                      &result[0], count);
  return result;
}

std::string utf8(const std::wstring& text)
{
  int count = WideCharToMultiByte(CP_UTF8, 0, text.data(), text.size(),
                                 nullptr, 0, nullptr, nullptr);
  std::string result(count, '\0');
  WideCharToMultiByte(CP_UTF8, 0, text.data(), text.size(), &result[0], count,
                      nullptr, nullptr);
  return result;
}

std::wstring windowsPath(const std::string& text)
{
  std::wstring value = wide(text);
  for (auto& c : value) if (c == L'/') c = L'\\';
  if (value.size() < 3 || !((value[1] == L':' && value[2] == L'\\') ||
                           value.substr(0, 2) == L"\\\\"))
    throw std::runtime_error("File drop requires absolute Windows paths");
  std::vector<wchar_t> buffer(32768);
  DWORD count = GetFullPathNameW(value.c_str(), buffer.size(), buffer.data(),
                                nullptr);
  if (!count || count >= buffer.size())
    throw std::runtime_error("Cannot normalize dropped path");
  return std::wstring(buffer.data(), count);
}

Config loadConfig()
{
  Config config;
  std::ifstream input;
  input.open(wide(static_cast<const char*>(mappedFileDropConfig)).c_str());
  if (!input) throw std::runtime_error("Cannot open mapped-file drop config");
  std::string line;
  while (std::getline(input, line)) {
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (line.empty() || line[0] == '#') continue;
    if (line.compare(0, 5, "port=") == 0) {
      size_t end;
      config.port = std::stoi(line.substr(5), &end);
      if (end != line.size() - 5) throw std::runtime_error("Invalid bridge port");
    } else if (line.compare(0, 6, "token=") == 0) {
      config.token = line.substr(6);
    } else if (line.compare(0, 4, "map\t") == 0) {
      auto split = line.find('\t', 4);
      if (split == std::string::npos) throw std::runtime_error("Invalid mapping");
      Mapping mapping{windowsPath(line.substr(4, split - 4)), line.substr(split + 1)};
      while (mapping.source.size() > 3 && mapping.source.back() == L'\\')
        mapping.source.pop_back();
      while (mapping.destination.size() > 1 && mapping.destination.back() == '/')
        mapping.destination.pop_back();
      if (mapping.destination.empty() || mapping.destination[0] != '/')
        throw std::runtime_error("Mapping destination must be an absolute Linux path");
      config.mappings.push_back(mapping);
    } else {
      throw std::runtime_error("Unknown mapped-file drop config entry");
    }
  }
  if (config.port < 1 || config.port > 65535 || config.token.size() < 32 ||
      config.token.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_") != std::string::npos ||
      config.mappings.empty())
    throw std::runtime_error("Incomplete or invalid mapped-file drop config");
  return config;
}

std::string mapFile(const std::string& value, const Config& config)
{
  auto path = windowsPath(value);
  DWORD attributes = GetFileAttributesW(path.c_str());
  if (attributes == INVALID_FILE_ATTRIBUTES || attributes & FILE_ATTRIBUTE_DIRECTORY)
    throw std::runtime_error("Dropped item is not an existing file");
  const Mapping* best = nullptr;
  for (const auto& mapping : config.mappings) {
    size_t size = mapping.source.size();
    if (path.size() < size || (path.size() > size &&
        mapping.source.back() != L'\\' && path[size] != L'\\')) continue;
    if (CompareStringOrdinal(path.data(), size, mapping.source.data(), size, TRUE) == CSTR_EQUAL &&
        (!best || size > best->source.size())) best = &mapping;
  }
  if (!best) throw std::runtime_error("No path mapping matches the dropped file");
  std::wstring suffix = path.substr(best->source.size());
  for (auto& c : suffix) if (c == L'\\') c = L'/';
  if (suffix.empty() || suffix[0] != L'/') suffix.insert(0, 1, L'/');
  return best->destination + utf8(suffix);
}

struct InternetCloser { void operator()(void* handle) { if (handle) WinHttpCloseHandle(handle); } };
using Internet = std::unique_ptr<void, InternetCloser>;

std::string bridgeRequest(const Config& config, const std::string& operation,
                          const std::string& payload, bool* accepted = nullptr,
                          bool* complete = nullptr)
{
  Internet session(WinHttpOpen(L"TigerVNC mapped file drop PoC", WINHTTP_ACCESS_TYPE_NO_PROXY,
                              WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0));
  if (!session) throw std::runtime_error("Cannot initialize drop transport");
  WinHttpSetTimeouts(session.get(), 2000, 2000, 3000, 12000);
  Internet connection(WinHttpConnect(session.get(), L"127.0.0.1", config.port, 0));
  if (!connection) throw std::runtime_error("Cannot connect to drop bridge");
  auto endpoint = wide(operation);
  Internet request(WinHttpOpenRequest(connection.get(), L"POST", endpoint.c_str(), nullptr,
                                    WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, 0));
  if (!request) throw std::runtime_error("Cannot create drop request");
  DWORD disabled = WINHTTP_DISABLE_REDIRECTS;
  WinHttpSetOption(request.get(), WINHTTP_OPTION_DISABLE_FEATURE, &disabled, sizeof(disabled));
  auto header = wide("Content-Type: text/plain; charset=utf-8\r\nX-VNC-Drop-Token: " + config.token + "\r\n");
  if (!WinHttpSendRequest(request.get(), header.c_str(), header.size(),
                          const_cast<char*>(payload.data()), payload.size(), payload.size(), 0) ||
      !WinHttpReceiveResponse(request.get(), nullptr))
    throw std::runtime_error("Drop bridge unavailable or timed out; check SSH tunnel/helper");
  DWORD status = 0, size = sizeof(status);
  if (!WinHttpQueryHeaders(request.get(), WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                          WINHTTP_HEADER_NAME_BY_INDEX, &status, &size, WINHTTP_NO_HEADER_INDEX))
    throw std::runtime_error("Cannot read drop bridge response");
  auto readFlag = [&](const wchar_t* name, bool* flag) {
    if (!flag || status != 200) return;
    wchar_t value[4] = {};
    DWORD valueSize = sizeof(value);
    if (!WinHttpQueryHeaders(request.get(), WINHTTP_QUERY_CUSTOM,
          name, value, &valueSize, WINHTTP_NO_HEADER_INDEX) ||
        (wcscmp(value, L"1") != 0 && wcscmp(value, L"0") != 0))
      throw std::runtime_error("Missing or invalid drag status response");
    *flag = wcscmp(value, L"1") == 0;
  };
  readFlag(L"X-VNC-Drop-Accepted", accepted);
  readFlag(L"X-VNC-Drop-Complete", complete);
  char buffer[2048];
  DWORD received;
  std::string response;
  do {
    received = 0;
    if (!WinHttpReadData(request.get(), buffer, sizeof(buffer), &received))
      throw std::runtime_error("Cannot read drop bridge response");
    response.append(buffer, received);
    if (response.size() > 8192) throw std::runtime_error("Oversized bridge response");
  } while (received);
  if (status != 200)
    throw std::runtime_error("File drag rejected: " + response);
  return response;
}

struct LiveDrag {
  std::mutex mutex;
  std::condition_variable changed;
  std::vector<std::string> files;
  std::string id;
  std::string error;
  int x = -1, y = -1;
  unsigned sequence = 0, acceptedSequence = 0;
  bool accepted = false, cancel = false, drop = false, done = false;
};

void reportDragError(void* data)
{
  std::unique_ptr<std::string> message(static_cast<std::string*>(data));
  fl_alert("%s", message->c_str());
}

void liveWorker(std::shared_ptr<LiveDrag> drag)
{
  Config config;
  bool configured = false;
  bool dropping = false;
  try {
    // Filesystem validation and network requests stay off the OLE/UI thread.
    config = loadConfig();
    configured = true;
    std::ostringstream begin;
    begin << drag->id << '\n';
    for (const auto& file : drag->files) begin << mapFile(file, config) << '\n';
    if (begin.str().size() > 65536) throw std::runtime_error("File list is too large");
    for (int attempt = 0; ; ++attempt) {
      {
        std::lock_guard<std::mutex> lock(drag->mutex);
        if (drag->cancel) throw std::runtime_error("Drag cancelled");
      }
      try { bridgeRequest(config, "/begin", begin.str()); break; }
      catch (const std::exception&) {
        if (attempt == 9) throw;
        std::unique_lock<std::mutex> lock(drag->mutex);
        drag->changed.wait_for(lock, std::chrono::milliseconds(100));
      }
    }
    while (true) {
      int x, y;
      unsigned sequence;
      bool cancel, drop;
      {
        std::unique_lock<std::mutex> lock(drag->mutex);
        drag->changed.wait_for(lock, std::chrono::milliseconds(80));
        x = drag->x; y = drag->y; sequence = drag->sequence;
        cancel = drag->cancel; drop = drag->drop;
      }
      if (cancel) break;
      std::ostringstream body;
      body << drag->id << '\n' << x << '\t' << y << '\n';
      if (drop) {
        dropping = true;
        bool complete = false;
        bridgeRequest(config, "/finish", body.str(), nullptr, &complete);
        auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(300);
        while (!complete && std::chrono::steady_clock::now() < deadline) {
          std::this_thread::sleep_for(std::chrono::milliseconds(200));
          bridgeRequest(config, "/status", drag->id + "\n", nullptr, &complete);
        }
        if (!complete) throw std::runtime_error("Application did not finish the file drop within five minutes");
        break;
      }
      bool accepted = false;
      bridgeRequest(config, "/motion", body.str(), &accepted);
      std::lock_guard<std::mutex> lock(drag->mutex);
      if (drag->sequence == sequence && !drag->cancel) {
        drag->accepted = accepted;
        drag->acceptedSequence = sequence;
      }
    }
  } catch (const std::exception& exc) {
    {
      std::lock_guard<std::mutex> lock(drag->mutex);
      drag->error = exc.what();
    }
    if (dropping) Fl::awake(reportDragError, new std::string(exc.what()));
  }
  if (configured) {
    try { bridgeRequest(config, "/cancel", drag->id + "\n"); }
    catch (const std::exception&) {}
  }
  std::lock_guard<std::mutex> lock(drag->mutex);
  drag->done = true;
  drag->accepted = false;
}

std::vector<std::string> dragFiles(IDataObject* object)
{
  FORMATETC format = {CF_HDROP, nullptr, DVASPECT_CONTENT, -1, TYMED_HGLOBAL};
  STGMEDIUM medium = {};
  if (!object || FAILED(object->GetData(&format, &medium)))
    throw std::runtime_error("Only existing Windows files can be dragged");
  std::vector<std::string> files;
  try {
    HDROP drop = static_cast<HDROP>(medium.hGlobal);
    UINT count = DragQueryFileW(drop, 0xffffffff, nullptr, 0);
    if (!count || count > 128) throw std::runtime_error("Invalid file count");
    size_t bytes = 0;
    for (UINT i = 0; i < count; ++i) {
      UINT length = DragQueryFileW(drop, i, nullptr, 0);
      if (!length || length > 32767) throw std::runtime_error("Invalid filename");
      std::vector<wchar_t> path(length + 1);
      if (DragQueryFileW(drop, i, path.data(), path.size()) != length)
        throw std::runtime_error("Cannot read dropped filename");
      auto file = utf8(std::wstring(path.data(), length));
      if (file.find_first_of("\r\n\t") != std::string::npos)
        throw std::runtime_error("Invalid filename characters");
      bytes += file.size();
      if (bytes > 65536) throw std::runtime_error("File list is too large");
      files.push_back(file);
    }
  } catch (...) {
    ReleaseStgMedium(&medium);
    throw;
  }
  ReleaseStgMedium(&medium);
  return files;
}

class NativeDropTarget final : public IDropTarget {
public:
  explicit NativeDropTarget(Fl_Widget* viewport_) : refs(1), viewport(viewport_) {}
  HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid, void** result) override {
    if (!result) return E_POINTER;
    *result = nullptr;
    if (IsEqualIID(iid, IID_IUnknown) || IsEqualIID(iid, IID_IDropTarget)) {
      *result = static_cast<IDropTarget*>(this); AddRef(); return S_OK;
    }
    return E_NOINTERFACE;
  }
  ULONG STDMETHODCALLTYPE AddRef() override { return ++refs; }
  ULONG STDMETHODCALLTYPE Release() override {
    ULONG remaining = --refs;
    if (!remaining) delete this;
    return remaining;
  }
  HRESULT STDMETHODCALLTYPE DragEnter(IDataObject* object, DWORD, POINTL point,
                                       DWORD* effect) override {
    cancel();
    offeredCopy = (*effect & DROPEFFECT_COPY) != 0;
    *effect = DROPEFFECT_NONE;
    if (!offeredCopy || !mappedFileDropEnabled()) return S_OK;
    try {
      auto next = std::make_shared<LiveDrag>();
      next->files = dragFiles(object);
      GUID guid;
      if (FAILED(CoCreateGuid(&guid))) throw std::runtime_error("Cannot create drag ID");
      char id[40];
      snprintf(id, sizeof(id), "%08lx-%04x-%04x-%02x%02x-%02x%02x%02x%02x%02x%02x",
        static_cast<unsigned long>(guid.Data1), guid.Data2, guid.Data3,
        guid.Data4[0], guid.Data4[1], guid.Data4[2], guid.Data4[3],
        guid.Data4[4], guid.Data4[5], guid.Data4[6], guid.Data4[7]);
      next->id = id;
      state = next;
      Fl::lock(); Fl::unlock();
      POINT cursor;
      if (GetCursorPos(&cursor)) { point.x = cursor.x; point.y = cursor.y; }
      move(point);
      std::thread(liveWorker, next).detach();
    } catch (const std::exception&) { cancel(); }
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE DragOver(DWORD, POINTL point, DWORD* effect) override {
    *effect = DROPEFFECT_NONE;
    if (!mappedFileDropEnabled()) { cancel(); return S_OK; }
    move(point);
    if (state && offeredCopy) {
      std::lock_guard<std::mutex> lock(state->mutex);
      if (!state->done && state->accepted && state->acceptedSequence == state->sequence)
        *effect = DROPEFFECT_COPY;
    }
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE DragLeave() override { cancel(); return S_OK; }
  HRESULT STDMETHODCALLTYPE Drop(IDataObject*, DWORD, POINTL point, DWORD* effect) override {
    DragOver(0, point, effect);
    if (*effect != DROPEFFECT_COPY || !state) { cancel(); return S_OK; }
    {
      std::lock_guard<std::mutex> lock(state->mutex);
      state->drop = true;
      state->changed.notify_one();
    }
    state.reset();
    return S_OK;
  }
  void cancel() {
    if (state) {
      std::lock_guard<std::mutex> lock(state->mutex);
      state->cancel = true;
      state->accepted = false;
      state->changed.notify_one();
    }
    state.reset();
  }
private:
  ~NativeDropTarget() { cancel(); }
  void move(POINTL point) {
    if (!state) return;
    Fl_Window* window = viewport->window();
    while (window && window->parent()) window = window->window();
    if (!window) return;
    // GetCursorPos and ScreenToClient share FLTK's DPI virtualization context.
    POINT client = {point.x, point.y};
    ScreenToClient(fl_xid(window), &client);
    int x = client.x - viewport->x(), y = client.y - viewport->y();
    if (x < 0 || y < 0 || x >= viewport->w() || y >= viewport->h()) x = y = -1;
    std::lock_guard<std::mutex> lock(state->mutex);
    if (state->x != x || state->y != y) {
      state->x = x; state->y = y; ++state->sequence;
      state->accepted = false;
    }
    state->changed.notify_one();
  }
  std::atomic<ULONG> refs;
  Fl_Widget* viewport;
  bool offeredCopy = false;
  std::shared_ptr<LiveDrag> state;
};
}

// FLTK's original target is restored when the viewport is destroyed.
extern IDropTarget* flIDropTarget;

namespace {
class DropController {
public:
  explicit DropController(Fl_Widget* viewport_) : viewport(viewport_),
      target(new NativeDropTarget(viewport_)) { Fl::add_timeout(.1, attach, this); }
  ~DropController() {
    Fl::remove_timeout(attach, this);
    detach();
    target->cancel();
    target->Release();
  }
private:
  void detach() {
    if (!hwnd) return;
    if (IsWindow(hwnd)) {
      RevokeDragDrop(hwnd);
      RegisterDragDrop(hwnd, flIDropTarget);
    }
    flIDropTarget->Release();
    hwnd = nullptr;
  }
  static void attach(void* data) {
    auto self = static_cast<DropController*>(data);
    Fl_Window* window = self->viewport->window();
    while (window && window->parent()) window = window->window();
    HWND hwnd = window && window->shown() ? fl_xid(window) : nullptr;
    if (hwnd != self->hwnd) {
      self->detach();
      if (hwnd) {
        flIDropTarget->AddRef();
        RevokeDragDrop(hwnd);
        if (SUCCEEDED(RegisterDragDrop(hwnd, self->target))) self->hwnd = hwnd;
        else { RegisterDragDrop(hwnd, flIDropTarget); flIDropTarget->Release(); }
      }
    }
    Fl::repeat_timeout(.25, attach, data);
  }
  Fl_Widget* viewport;
  NativeDropTarget* target;
  HWND hwnd = nullptr;
};
}

void* installMappedFileDrag(Fl_Widget* viewport)
{
  return static_cast<const char*>(mappedFileDropConfig)[0] ? new DropController(viewport) : nullptr;
}

void removeMappedFileDrag(void* controller)
{
  delete static_cast<DropController*>(controller);
}

bool mappedFileDropEnabled()
{
  return !viewOnly && static_cast<const char*>(mappedFileDropConfig)[0];
}

#else
bool mappedFileDropEnabled() { return false; }
void* installMappedFileDrag(Fl_Widget*) { return nullptr; }
void removeMappedFileDrag(void*) {}
#endif
