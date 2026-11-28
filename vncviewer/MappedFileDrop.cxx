#ifdef HAVE_CONFIG_H
#include <config.h>
#endif

#include "MappedFileDrop.h"
#include "parameters.h"

#ifdef WIN32
#include <windows.h>
#include <winhttp.h>
#include <FL/Fl.H>
#include <FL/fl_ask.H>
#include <FL/fl_utf8.h>
#include <atomic>
#include <cstring>
#include <fstream>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace {
std::atomic<bool> busy(false);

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

void postDrop(const Config& config, const std::string& payload)
{
  Internet session(WinHttpOpen(L"TigerVNC mapped file drop PoC", WINHTTP_ACCESS_TYPE_NO_PROXY,
                              WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0));
  if (!session) throw std::runtime_error("Cannot initialize drop transport");
  WinHttpSetTimeouts(session.get(), 2000, 2000, 3000, 12000);
  Internet connection(WinHttpConnect(session.get(), L"127.0.0.1", config.port, 0));
  if (!connection) throw std::runtime_error("Cannot connect to drop bridge");
  Internet request(WinHttpOpenRequest(connection.get(), L"POST", L"/drop", nullptr,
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
  char buffer[2048];
  DWORD received = 0;
  WinHttpReadData(request.get(), buffer, sizeof(buffer) - 1, &received);
  if (status != 200)
    throw std::runtime_error("File drop rejected: " + std::string(buffer, received));
}

void finish(void* data)
{
  std::unique_ptr<std::string> result(static_cast<std::string*>(data));
  busy = false;
  if (!result->empty()) fl_alert("%s", result->c_str());
}
}

bool mappedFileDropEnabled()
{
  return !viewOnly && static_cast<const char*>(mappedFileDropConfig)[0];
}

void submitMappedFileDrop(const char* data, int length, int x, int y)
{
  if (busy.exchange(true)) {
    fl_alert("A mapped-file drop is still in progress");
    return;
  }
  try {
    Config config = loadConfig();
    if (length <= 0 || length > 65536 || memchr(data, 0, length))
      throw std::runtime_error("Invalid file drop payload");
    std::istringstream input(std::string(data, length));
    std::ostringstream payload;
    payload << x << '\t' << y << '\n';
    std::string line;
    int count = 0;
    while (std::getline(input, line)) {
      if (!line.empty() && line.back() == '\r') line.pop_back();
      if (line.empty() || line.find('\t') != std::string::npos || ++count > 128)
        throw std::runtime_error("Invalid file list");
      payload << mapFile(line, config) << '\n';
    }
    if (!count || payload.str().size() > 65536)
      throw std::runtime_error("Invalid file list size");
    Fl::lock();
    Fl::unlock();
    std::string body = payload.str();
    std::thread([config, body]() {
      auto result = new std::string;
      try { postDrop(config, body); }
      catch (const std::exception& exc) { *result = exc.what(); }
      Fl::awake(finish, result);
    }).detach();
  } catch (const std::exception& exc) {
    busy = false;
    fl_alert("%s", exc.what());
  }
}

#else
bool mappedFileDropEnabled() { return false; }
void submitMappedFileDrop(const char*, int, int, int) {}
#endif
