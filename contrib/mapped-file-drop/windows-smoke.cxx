// Exercise the Windows mapping and transport code against a real X11 target.
#include "../../vncviewer/MappedFileDrop.cxx"

core::StringParameter mappedFileDropConfig("MappedFileDropConfig", "Config", "");
core::BoolParameter viewOnly("ViewOnly", "View only", false);

int main(int argc, char** argv)
{
  if (argc < 5) {
    fprintf(stderr, "Usage: mapped-file-drop-smoke CONFIG X Y FILE...\n");
    return 2;
  }
  try {
    mappedFileDropConfig.setParam(argv[1]);
    Config config = loadConfig();
    std::ostringstream payload;
    payload << std::stoi(argv[2]) << '\t' << std::stoi(argv[3]) << '\n';
    for (int i = 4; i < argc; ++i) {
      auto mapped = mapFile(argv[i], config);
      printf("%s -> %s\n", argv[i], mapped.c_str());
      payload << mapped << '\n';
    }
    postDrop(config, payload.str());
    puts("PASS Windows mapping and bridge transport");
    return 0;
  } catch (const std::exception& exc) {
    fprintf(stderr, "%s\n", exc.what());
    return 1;
  }
}
