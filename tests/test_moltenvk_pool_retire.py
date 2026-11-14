"""A MoltenVK command pool is not destroyed in the same wait that retires it.

recording_refresh_pools (gpu/vk/vk_replay.cpp) makes a slot's pools again so MoltenVK's
private copies die with the old pool. The fence wait that frees the slot returns from a
Metal completion handler, and that queue can still call returnAllocation on the pool.
Destroying it there aborts in std::mutex::lock. The pools are destroyed only once a later
submit (a higher timeline value) has been waited out. A failed refresh leaves the live
pools alone. No GPU or game.

python -I -B tests/test_moltenvk_pool_retire.py --cxx clang++ --headers <Vulkan headers>
"""
import argparse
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
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <vector>
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr, "FAIL:%d %s\n", __LINE__, #x); std::exit(1); } } while (0)

struct Device { VkDevice device = (VkDevice)1; uint32_t queue_family = 0; } dev;
static std::vector<uint64_t> destroyed;
static uint64_t next_handle = 100;
static int fail_creates = 0;

static uint64_t hid(const void* p) { return (uint64_t)(uintptr_t)p; }

VkResult vkCreateCommandPool(VkDevice, const VkCommandPoolCreateInfo*, const VkAllocationCallbacks*, VkCommandPool* pool) {
    if (fail_creates > 0) { fail_creates--; return VK_ERROR_OUT_OF_HOST_MEMORY; }
    *pool = (VkCommandPool)(uintptr_t)next_handle++;
    return VK_SUCCESS;
}
VkResult vkAllocateCommandBuffers(VkDevice, const VkCommandBufferAllocateInfo*, VkCommandBuffer* cmd) {
    *cmd = (VkCommandBuffer)(uintptr_t)next_handle++;
    return VK_SUCCESS;
}
void vkDestroyCommandPool(VkDevice, VkCommandPool pool, const VkAllocationCallbacks*) {
    destroyed.push_back(hid(pool));
}

struct Recording {
    VkCommandPool pool = VK_NULL_HANDLE;
    VkCommandPool upload_pool = VK_NULL_HANDLE;
    VkCommandPool init_pool = VK_NULL_HANDLE;
    VkCommandBuffer cmd = VK_NULL_HANDLE;
    VkCommandBuffer upload = VK_NULL_HANDLE;
    VkCommandBuffer init = VK_NULL_HANDLE;
    uint64_t value = 0;
    int slot = 0;
};
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cxx", default="clang++")
    parser.add_argument("--headers", required=True, type=Path)
    args = parser.parse_args()
    src = (ROOT / "gpu/vk/vk_replay.cpp").read_text(encoding="utf-8")
    body = block(src, "bool recording_refresh_pools(Recording& r)")
    if "graves.front().value < r.value" not in body:
        raise SystemExit("recording_refresh_pools no longer waits for a later submit before destroy")
    cpp = r"""
bool seen(uint64_t h) {
    for (uint64_t d : destroyed) if (d == h) return true;
    return false;
}
Recording fresh(uint64_t value, bool with_init) {
    Recording r;
    r.value = value;
    r.pool = (VkCommandPool)(uintptr_t)next_handle++;
    r.upload_pool = (VkCommandPool)(uintptr_t)next_handle++;
    r.cmd = (VkCommandBuffer)(uintptr_t)next_handle++;
    r.upload = (VkCommandBuffer)(uintptr_t)next_handle++;
    if (with_init) {
        r.init_pool = (VkCommandPool)(uintptr_t)next_handle++;
        r.init = (VkCommandBuffer)(uintptr_t)next_handle++;
    }
    return r;
}
int main() {
    Recording a = fresh(10, true);
    const uint64_t a_pool = hid(a.pool), a_up = hid(a.upload_pool), a_init = hid(a.init_pool);
    CHECK(recording_refresh_pools(a));
    CHECK(destroyed.empty());
    CHECK(hid(a.pool) != a_pool && hid(a.upload_pool) != a_up && hid(a.init_pool) != a_init);
    const uint64_t a2_pool = hid(a.pool), a2_up = hid(a.upload_pool), a2_init = hid(a.init_pool);

    Recording same = fresh(10, false);
    const uint64_t same_pool = hid(same.pool), same_up = hid(same.upload_pool);
    CHECK(recording_refresh_pools(same));
    CHECK(!seen(a_pool) && !seen(a_up) && !seen(a_init));
    CHECK(!seen(same_pool) && !seen(same_up));

    Recording later = fresh(11, false);
    const uint64_t later_pool = hid(later.pool), later_up = hid(later.upload_pool);
    CHECK(recording_refresh_pools(later));
    CHECK(seen(a_pool) && seen(a_up) && seen(a_init));
    CHECK(seen(same_pool) && seen(same_up));
    CHECK(!seen(a2_pool) && !seen(a2_up) && !seen(a2_init));
    CHECK(!seen(later_pool) && !seen(later_up));
    CHECK(!seen(hid(later.pool)) && !seen(hid(later.upload_pool)));

    Recording kept = fresh(12, false);
    const uint64_t kept_pool = hid(kept.pool), kept_up = hid(kept.upload_pool);
    fail_creates = 1;
    CHECK(!recording_refresh_pools(kept));
    CHECK(hid(kept.pool) == kept_pool && hid(kept.upload_pool) == kept_up);
    CHECK(!seen(kept_pool) && !seen(kept_up));
    return 0;
}
"""
    with tempfile.TemporaryDirectory(prefix="hookshot-pool-retire-") as temp:
        path = Path(temp) / "retire.cpp"
        exe = Path(temp) / "retire"
        path.write_text(FIXTURE + body + cpp, encoding="utf-8")
        subprocess.run(
            [args.cxx, "-std=c++20", "-O0", "-Wall", "-Wextra", "-Werror",
             "-Wno-missing-field-initializers",
             "-I", str(args.headers), str(path), "-o", str(exe)],
            check=True,
        )
        subprocess.run([str(exe)], check=True)
    print("moltenvk pool retire: pass")


if __name__ == "__main__":
    main()
