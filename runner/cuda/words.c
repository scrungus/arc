/* Fixed CUDA Driver API experiment. Return raw device readings to the evaluator. */
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>

#define LOAD(name, signature) int (*name) signature = dlsym(driver, #name); \
    if (!name) { fprintf(stderr, "driver missing %s\n", #name); return 2; }
#define CHECK(call) do { int rc = (call); if (rc) { \
    fprintf(stderr, "%s returned CUDA error %d\n", #call, rc); return 3; } } while (0)

int main(void) {
    void *driver = dlopen("/opt/arc/libcuda.so.1", RTLD_NOW);
    if (!driver) return 2;
    LOAD(cuInit, (unsigned));
    LOAD(cuDeviceGetCount, (int *));
    LOAD(cuDeviceGet, (int *, int));
    LOAD(cuDeviceGetName, (char *, int, int));
    LOAD(cuCtxCreate_v2, (void **, unsigned, int));
    LOAD(cuMemAlloc_v2, (uint64_t *, size_t));
    LOAD(cuMemsetD32_v2, (uint64_t, unsigned, size_t));
    LOAD(cuMemcpyDtoH_v2, (void *, uint64_t, size_t));
    LOAD(cuMemFree_v2, (uint64_t));
    LOAD(cuCtxDestroy_v2, (void *));
    int device, count;
    char model[128] = {0};
    void *context;
    uint64_t allocation;
    uint32_t words[64];
    CHECK(cuInit(0));
    CHECK(cuDeviceGetCount(&count));
    if (count != 1) return 4;
    CHECK(cuDeviceGet(&device, 0));
    CHECK(cuDeviceGetName(model, sizeof model, device));
    CHECK(cuCtxCreate_v2(&context, 0, device));
    CHECK(cuMemAlloc_v2(&allocation, sizeof words));
    CHECK(cuMemsetD32_v2(allocation, 7, 64));
    CHECK(cuMemcpyDtoH_v2(words, allocation, sizeof words));
    CHECK(cuMemFree_v2(allocation));
    CHECK(cuCtxDestroy_v2(context));
    puts(model);
    for (int i = 0; i < 64; ++i) printf("%u%c", words[i], i == 63 ? '\n' : ' ');
    return 0;
}
