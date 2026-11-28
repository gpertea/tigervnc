// Exercise the Windows mapping and transport code against a real X11 target.
#include "../../vncviewer/MappedFileDrop.cxx"

core::StringParameter mappedFileDropConfig("MappedFileDropConfig", "Config", "");
core::BoolParameter viewOnly("ViewOnly", "View only", false);

int main(int argc, char** argv)
{
  bool live = argc > 1 && (strcmp(argv[1], "--live-drop") == 0 ||
                           strcmp(argv[1], "--live-cancel") == 0);
  int first = live ? 2 : 1;
  if (argc < first + 4) {
    fprintf(stderr, "Usage: mapped-file-drop-smoke [--live-drop|--live-cancel] CONFIG X Y FILE...\n");
    return 2;
  }
  try {
    mappedFileDropConfig.setParam(argv[first]);
    Config config = loadConfig();
    if (live) {
      Fl::lock(); Fl::unlock();
      auto state = std::make_shared<LiveDrag>();
      GUID guid;
      if (FAILED(CoCreateGuid(&guid))) throw std::runtime_error("Cannot create test ID");
      char id[40];
      snprintf(id, sizeof(id), "%08lx%04x%04x%02x%02x%02x%02x%02x%02x%02x%02x",
        static_cast<unsigned long>(guid.Data1), guid.Data2, guid.Data3,
        guid.Data4[0], guid.Data4[1], guid.Data4[2], guid.Data4[3],
        guid.Data4[4], guid.Data4[5], guid.Data4[6], guid.Data4[7]);
      state->id = id;
      state->x = std::stoi(argv[first+1]); state->y = std::stoi(argv[first+2]);
      for (int i = first+3; i < argc; ++i) state->files.push_back(argv[i]);
      std::thread worker(liveWorker, state);
      bool accepted = false;
      for (int i = 0; i < 100; ++i) {
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
        std::lock_guard<std::mutex> lock(state->mutex);
        if (state->done) break;
        if (state->accepted) { accepted = true; break; }
      }
      {
        std::lock_guard<std::mutex> lock(state->mutex);
        state->cancel = !accepted || strcmp(argv[1], "--live-cancel") == 0;
        state->drop = accepted && !state->cancel;
        state->changed.notify_one();
      }
      worker.join();
      if (!accepted || !state->error.empty())
        throw std::runtime_error("Live drag failed: " + state->error);
      puts("PASS Windows live hover worker and terminal action");
      return 0;
    }
    std::ostringstream payload;
    payload << std::stoi(argv[first+1]) << '\t' << std::stoi(argv[first+2]) << '\n';
    for (int i = first+3; i < argc; ++i) {
      auto mapped = mapFile(argv[i], config);
      printf("%s -> %s\n", argv[i], mapped.c_str());
      payload << mapped << '\n';
    }
    bridgeRequest(config, "/drop", payload.str());
    puts("PASS Windows mapping and bridge transport");
    return 0;
  } catch (const std::exception& exc) {
    fprintf(stderr, "%s\n", exc.what());
    return 1;
  }
}
