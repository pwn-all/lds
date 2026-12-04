# Apple's ICU as the WebKit Windows port's ICU (overlay of WebKitRequirements' "icu" port, build.cmd's
# VCPKG_OVERLAY_PORTS): the source build.sh builds for the Linux prefix (apple-oss-distributions/ICU, the same commit and
# SHA-256), with WebKitRequirements' CMake build of ICU (its patches 0001-0003 at the registry baseline WebKit pins), and
# Apple's data: build.sh's icudt78l.dat (ICU's little-endian ASCII archive, the same bytes on every little-endian
# host), which LDS_APPLE_ICU_DATA names and its SHA-256 pins. Every port of the build (harfbuzz, libxml2) and WebKit
# then use this one ICU, so Intl's locales, time zones, formats and collation are Apple's, as on Linux.
set(VERSION_MAJOR 78)
set(VERSION_MINOR 1)
set(APPLE_ICU_TAG ICU-76142.5.1.200)  # build.sh's APPLE_ICU_TAG: macOS 26.5's, ICU 78.1, CLDR 48
set(APPLE_ICU_COMMIT b7321cfa96c67c5985d04e0ae7fa0f5a95e29ba7)
set(APPLE_ICU_DATA_SHA256 450600b16086c3c8c873edf2cf0b7132539df9b56eda182450c87e6f47f4ef03)  # with build.sh's tz 2026e (ICU_TZ_*)
set(REQUIREMENTS https://raw.githubusercontent.com/WebKitForWindows/WebKitRequirements/0895db3bb0f653fab1ef3d377d2c231c971063df/ports/icu/patches)

vcpkg_download_distfile(ARCHIVE
    URLS https://github.com/apple-oss-distributions/ICU/archive/${APPLE_ICU_COMMIT}.tar.gz
    FILENAME apple-icu-${APPLE_ICU_COMMIT}.tar.gz
    SHA512 202c38cabed37c9b94c13cf1cef05479644a2ebf7c63a46d08ca00f25a727a8e3e263a9bb3c4c621c6371f4535553c7d4bdf4cc86100f277bb64e205e8601423
)
# WebKitRequirements' CMake build (LibCMaker's), its install layout on Windows and its cross-build hooks; not its 0004
# (pkgdata for a non-Windows host), which Apple's pkgdata.cpp does not take
set(PATCHES "")
foreach(patch IN ITEMS
        "0001-Add-CMake-platform.patch@b2a0d1028c478c95761cb66c2c69a2fa093d850d6b128c08235c976c50781f5b87a544f09d6d03303d6a48c9238329f1dc8c815facfb1717be307485b56c1164"
        "0002-Remove-install-suffix-on-Windows.patch@651a5324770015f3bd1e288bf0ceac998ce71794968253a0eaac615d479c4a0de2ad91538664b1373a11f22368b0c31e55abd4936a4b96016483e08d0c7e3642"
        "0003-Support-cross-compilation-in-CMake-build.patch@65c9b411fbf62ac974d3d7fadf2639de1167d2a6525d9c4f255a78bec3978205971fd7b4ab91270cd54e562eddd6d8b73909bbf51e4e0193aacbc41de3dab919")
    string(REPLACE "@" ";" parts "${patch}")
    list(GET parts 0 name)
    list(GET parts 1 sha512)
    vcpkg_download_distfile(file URLS ${REQUIREMENTS}/${name} FILENAME webkitrequirements-icu-${name} SHA512 ${sha512})
    list(APPEND PATCHES ${file})
endforeach()

vcpkg_extract_source_archive(SOURCE_ROOT ARCHIVE ${ARCHIVE})
set(SOURCE_PATH ${SOURCE_ROOT}/icu/icu4c)
vcpkg_apply_patches(SOURCE_PATH ${SOURCE_PATH} PATCHES ${PATCHES})

# Apple's data archive (build.sh's share/icuapple/78.1/icudt78l.dat): the CMake build packs it into icudt78.dll
set(DATA "$ENV{LDS_APPLE_ICU_DATA}")
if(NOT EXISTS "${DATA}")
    message(FATAL_ERROR "LDS_APPLE_ICU_DATA must name build.sh's icudt78l.dat (share/icuapple/78.1 of the Linux prefix)")
endif()
file(SHA256 "${DATA}" data_sha256)
if(NOT data_sha256 STREQUAL APPLE_ICU_DATA_SHA256)
    message(FATAL_ERROR "${DATA}: SHA-256 ${data_sha256}, not build.sh's ${APPLE_ICU_DATA_SHA256}")
endif()
file(COPY "${DATA}" DESTINATION ${SOURCE_PATH}/source/data/in)

# As build.sh: ICU's versioned symbol names (Apple's header turns renaming off), and the C++ and internal API while ICU
# itself builds (Apple's headers hide them; WebKit uses the C API only). UChar is char16_t, as ICU's own build makes it
# (U_ALL_IMPLEMENTATION, which this CMake build does not define) and WebKit's UCHAR_TYPE: Apple's header defaults to
# uint16_t
set(uconfig ${SOURCE_PATH}/source/common/unicode/uconfig.h)
file(READ ${uconfig} text)
file(WRITE ${uconfig} "/* Local Device Studio: versioned names, as build.sh's Linux build */\n#define U_DISABLE_RENAMING 0\n${text}")
string(APPEND VCPKG_C_FLAGS " -DU_SHOW_CPLUSPLUS_API=1 -DU_SHOW_INTERNAL_API=1 -DUCHAR_TYPE=char16_t")
string(APPEND VCPKG_CXX_FLAGS " -DU_SHOW_CPLUSPLUS_API=1 -DU_SHOW_INTERNAL_API=1 -DUCHAR_TYPE=char16_t")

# MSVC's cl, as WebKitRequirements' port builds ICU (clang-cl rejects ICU 78's dllexport on deleted members). Apple's
# changes assume a POSIX compiler in a few of the tools' lines: GCC's format(printf) attribute, which cl does not know,
# and PATH_MAX for path buffers; a forced include gives cl neither attribute (every other use in ICU is behind a GCC or
# clang check) and Windows' MAX_PATH
set(compat ${SOURCE_PATH}/source/common/lds_msvc_compat.h)
file(WRITE ${compat} "/* Local Device Studio: what Apple's ICU changes take from a POSIX compiler, for MSVC's cl */
#if defined(_MSC_VER) && !defined(__clang__)
#define __attribute__(x)
#endif
#if defined(_WIN32) && !defined(PATH_MAX)
#define PATH_MAX 260 /* MAX_PATH */
#endif
")
string(APPEND VCPKG_C_FLAGS " /FI${compat}")
string(APPEND VCPKG_CXX_FLAGS " /FI${compat}")
vcpkg_cmake_configure(
    SOURCE_PATH ${SOURCE_PATH}/source
    OPTIONS
        -DICU_ENABLE_PLUGINS=OFF
        -DICU_ENABLE_EXTRAS=OFF
        -DICU_ENABLE_SAMPLES=OFF
        -DICU_ENABLE_TESTS=OFF
        -DICU_ENABLE_TOOLS=ON
        -DICU_CROSS_COMPILING=OFF
)
vcpkg_cmake_install()
vcpkg_copy_pdbs()
vcpkg_cmake_config_fixup(CONFIG_PATH lib/cmake/ICU)
vcpkg_fixup_pkgconfig()

# the tools, as WebKitRequirements' port arranges them
file(MAKE_DIRECTORY ${CURRENT_PACKAGES_DIR}/tools/icu)
foreach(tool genbrk gencfu gencnval gendict genrb gentest pkgdata makeconv icuinfo)
    file(REMOVE ${CURRENT_PACKAGES_DIR}/debug/bin/${tool}.exe)
    file(RENAME ${CURRENT_PACKAGES_DIR}/bin/${tool}.exe ${CURRENT_PACKAGES_DIR}/tools/icu/${tool}.exe)
endforeach()
foreach(tool genccode gencmn gennorm2 gensprep icupkg)
    file(REMOVE ${CURRENT_PACKAGES_DIR}/debug/sbin/${tool}.exe)
    file(RENAME ${CURRENT_PACKAGES_DIR}/sbin/${tool}.exe ${CURRENT_PACKAGES_DIR}/tools/icu/${tool}.exe)
endforeach()
vcpkg_copy_tool_dependencies(${CURRENT_PACKAGES_DIR}/tools/icu)
file(REMOVE_RECURSE ${CURRENT_PACKAGES_DIR}/debug/include ${CURRENT_PACKAGES_DIR}/debug/share
                    ${CURRENT_PACKAGES_DIR}/debug/sbin ${CURRENT_PACKAGES_DIR}/sbin)

# Meson builds (libxml2, harfbuzz) find ICU through pkg-config, which the CMake build does not write
file(INSTALL ${CMAKE_CURRENT_LIST_DIR}/pkgconfig/release DESTINATION ${CURRENT_PACKAGES_DIR}/lib RENAME pkgconfig)
file(INSTALL ${CMAKE_CURRENT_LIST_DIR}/pkgconfig/debug DESTINATION ${CURRENT_PACKAGES_DIR}/debug/lib RENAME pkgconfig)

file(INSTALL ${SOURCE_ROOT}/icu/LICENSE DESTINATION ${CURRENT_PACKAGES_DIR}/share/icu RENAME copyright)
file(WRITE ${CURRENT_PACKAGES_DIR}/share/icu/version "${VERSION_MAJOR}.${VERSION_MINOR}.0")
# what native/webkit/win/manifest.py reads: this build's ICU is Apple's (feature apple_icu)
file(WRITE ${CURRENT_PACKAGES_DIR}/share/icu/apple-icu "${APPLE_ICU_TAG} ${APPLE_ICU_COMMIT} data ${APPLE_ICU_DATA_SHA256}\n")
