"""MoltenVK does not sample Switch ASTC; those blocks are decoded on upload.

vk_formats.cpp astc_native() is cut out and compiled with a stub device. Intel that reports
sampled-image still samples natively. MoltenVK does not, even when the format properties say it
can. RX_VK_ASTC_NATIVE=1 or 0 overrides either way. No GPU or game.

python -I -B tests/test_moltenvk_astc.py --cxx clang++ --headers <Vulkan headers>
"""
import argparse
import os
import subprocess
import tempfile
from pathlib import Path

RUN_ALL_ARGS = ["--cxx", "{cxx}", "--headers", "{vulkan_headers}"]

ROOT = Path(__file__).resolve().parents[1]


def block(text, marker):
    start = text.index(marker)
    end = text.index("{", start) + 1
    depth = 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


FIXTURE = r"""
#define VK_NO_PROTOTYPES
#include <vulkan/vulkan_core.h>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)
#include <cstdio>
struct Device { VkPhysicalDevice physical = (VkPhysicalDevice)1; VkDriverId driver_id = VK_DRIVER_ID_INTEL_OPEN_SOURCE_MESA; } dev;
static std::map<std::string, std::string> env;
static const char* getenv_stub(const char* name) {
    auto it = env.find(name);
    return it == env.end() ? nullptr : it->second.c_str();
}
#define getenv getenv_stub
void logf(const char*, ...) {}
static int sampled = 1;
static void vkGetPhysicalDeviceFormatProperties(VkPhysicalDevice, VkFormat, VkFormatProperties* p) {
    *p = {};
    if (sampled) p->optimalTilingFeatures = VK_FORMAT_FEATURE_SAMPLED_IMAGE_BIT;
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="clang++")
    parser.add_argument("--headers", required=True, type=Path)
    args = parser.parse_args()
    src = (ROOT / "gpu/vk/vk_formats.cpp").read_text(encoding="utf-8")
    if "dev.driver_id == VK_DRIVER_ID_MOLTENVK" not in src:
        raise SystemExit("astc_native no longer turns MoltenVK off native ASTC")
    if 'getenv("RX_VK_ASTC_NATIVE")' not in src:
        raise SystemExit("astc_native no longer has RX_VK_ASTC_NATIVE")
    body = block(src, "bool astc_native()")
    cases = [
        ("intel-sampled", "VK_DRIVER_ID_INTEL_OPEN_SOURCE_MESA", 1, {}, 1),
        ("intel-none", "VK_DRIVER_ID_INTEL_OPEN_SOURCE_MESA", 0, {}, 0),
        ("molten-sampled", "VK_DRIVER_ID_MOLTENVK", 1, {}, 0),
        ("molten-force", "VK_DRIVER_ID_MOLTENVK", 1, {"RX_VK_ASTC_NATIVE": "1"}, 1),
        ("intel-force-off", "VK_DRIVER_ID_INTEL_OPEN_SOURCE_MESA", 1, {"RX_VK_ASTC_NATIVE": "0"}, 0),
    ]
    with tempfile.TemporaryDirectory(prefix="hookshot-molten-astc-") as temp:
        for name, driver, samp, e, want in cases:
            cpp = Path(temp) / (name + ".cpp")
            exe = Path(temp) / name
            cpp.write_text(
                FIXTURE
                + body
                + """
int main() {
    sampled = %d;
    dev.driver_id = %s;
""" % (samp, driver)
                + "".join('    env["%s"] = "%s";\n' % (k, v) for k, v in e.items())
                + """
    CHECK(astc_native() == %d);
    return 0;
}
""" % want,
                encoding="utf-8",
            )
            subprocess.run(
                [args.cxx, "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
                 "-I", str(args.headers), str(cpp), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True, env={**os.environ, **e})
    print("moltenvk ASTC decode: %d cases pass" % len(cases))


if __name__ == "__main__":
    main()
