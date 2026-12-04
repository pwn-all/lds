# Local Device Studio (native/webkit mac 0020): ANGLE's Vulkan backend for the Cocoa port's libANGLE-shared.dylib, a
# static library of the WebKit tree's ANGLE (ANGLE_SRC: the series applied, 0071's Vulkan.cmake lists and fixes), built
# by mac/build-webgpu.py. The Xcode project keeps compiling everything else of ANGLE: mac 0020 gives it the same
# Vulkan defines and links this library in, so the two halves must be compiled alike: the flags and defines below are
# the ones the tree's Xcode project gives ANGLE (Configurations/Base.xcconfig, BaseTarget.xcconfig, build-webkit
# --release), checked against its response files.
cmake_minimum_required(VERSION 3.24)
project(lds_angle_vulkan C CXX OBJCXX)

include("${ANGLE_SRC}/Vulkan.cmake")
include("${ANGLE_SRC}/Compiler.cmake")

set(sources
    ${vulkan_backend_sources}
    ${angle_vulkan_common_sources}
    ${angle_translator_lib_spirv_sources}
    # ANGLE's vulkan_backend_apple_sources (src/libANGLE/renderer/vulkan/BUILD.gn), which Vulkan.cmake leaves out
    src/libANGLE/renderer/vulkan/mac/DisplayVkMac.mm
    src/libANGLE/renderer/vulkan/mac/IOSurfaceSurfaceVkMac.mm
    src/libANGLE/renderer/vulkan/mac/WindowSurfaceVkMac.mm
    # the SPIR-V translator's, which the Xcode project builds for no backend of its own (GatherDefaultUniforms: its
    # WebGPU backend's, excluded there)
    src/compiler/translator/tree_util/FindPreciseNodes.cpp
    src/compiler/translator/tree_ops/GatherDefaultUniforms.cpp
)
list(FILTER sources INCLUDE REGEX "\\.(c|cpp|mm)$")
list(TRANSFORM sources PREPEND "${ANGLE_SRC}/")

add_library(angle_vulkan_lds STATIC ${sources})
# mac 0020's ANGLE_VULKAN_DEFINES (BaseTarget.xcconfig) and Xcode's own, in this order
target_compile_definitions(angle_vulkan_lds PRIVATE
    ENGINEERING_BUILD=1 NDEBUG LIBGLESV2_IMPLEMENTATION LIBANGLE_IMPLEMENTATION ANGLE_CAPTURE_ENABLED=0
    ANGLE_ENABLE_METAL ANGLE_METAL_XCODE_BUILDS_SHADERS ANGLE_ENABLE_METAL_OWNERSHIP_IDENTITY
    ANGLE_ENABLE_VULKAN ANGLE_ENABLE_SWIFTSHADER ANGLE_SHARED_LIBVULKAN=1
    ANGLE_USE_CUSTOM_VULKAN_OUTSIDE_RENDER_PASS_CMD_BUFFERS=1 ANGLE_USE_CUSTOM_VULKAN_RENDER_PASS_CMD_BUFFERS=1
    ANGLE_VULKAN_API_PERF_COUNTERS_MODE=0 ANGLE_USE_CUSTOM_LIBVULKAN
    "ANGLE_VK_MOCK_ICD_JSON=\"angledata/VkICD_mock_icd.json\""
    VMA_DYNAMIC_VULKAN_FUNCTIONS=0 VMA_STATIC_VULKAN_FUNCTIONS=0 VMA_USE_STL_CONTAINERS=1
    VK_USE_PLATFORM_METAL_EXT # ANGLE's BUILD.gn on Apple (DisplayVkMac, WindowSurfaceVkMac, volk)
    $<$<COMPILE_LANGUAGE:OBJCXX>:OBJC_OLD_DISPATCH_PROTOTYPES=1>
)
target_include_directories(angle_vulkan_lds PRIVATE
    "${ANGLE_SRC}" "${ANGLE_SRC}/WebKit" "${ANGLE_SRC}/include" "${ANGLE_SRC}/src" "${ANGLE_SRC}/src/common/base"
    "${ANGLE_SRC}/src/common/third_party/xxhash" "${ANGLE_SRC}/third_party/zlib/google"
    "${LDS_ANGLE_VULKAN_DIR}/vulkan-headers/include" "${LDS_ANGLE_VULKAN_DIR}/vma/include"
    "${LDS_ANGLE_VULKAN_DIR}/spirv-headers/include" "${ANGLE_SRC}/src/third_party/volk"
)
target_compile_options(angle_vulkan_lds PRIVATE
    -Os -fno-common -fstrict-aliasing -fpascal-strings -fvisibility=hidden -w
    $<$<COMPILE_LANGUAGE:C>:-std=gnu99>
    $<$<COMPILE_LANGUAGE:CXX,OBJCXX>:-std=c++2b -stdlib=libc++ -fno-exceptions -fno-rtti -fno-sanitize=vptr
        -fvisibility-inlines-hidden -D_LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_EXTENSIVE>
    $<$<COMPILE_LANGUAGE:OBJCXX>:-fobjc-weak -fno-objc-arc>
)
