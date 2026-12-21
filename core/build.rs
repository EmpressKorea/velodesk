// Compiles ../cpp/velo_vision.cpp (C++20 AVX2 SIMD Vision Accelerator) statically into velodesk.exe
// and embeds velodesk.manifest (per-monitor-v2 DPI, Common Controls 6, Windows 10/11).
fn main() {
    let dir = std::env::var("CARGO_MANIFEST_DIR").expect("manifest dir");
    let core_dir = std::path::Path::new(&dir);
    let cpp_dir = core_dir.parent().expect("repo root").join("cpp");
    let manifest = core_dir.join("velodesk.manifest");

    println!("cargo:rerun-if-changed=velodesk.manifest");
    println!("cargo:rerun-if-changed={}", cpp_dir.join("velo_vision.hpp").display());
    println!("cargo:rerun-if-changed={}", cpp_dir.join("velo_vision.cpp").display());

    let target_env = std::env::var("CARGO_CFG_TARGET_ENV").unwrap_or_default();
    if target_env == "msvc" {
        println!("cargo:rustc-link-arg-bins=/MANIFEST:EMBED");
        println!("cargo:rustc-link-arg-bins=/MANIFESTINPUT:{}", manifest.display());
    }

    let mut build = cc::Build::new();
    build
        .cpp(true)
        .file(cpp_dir.join("velo_vision.cpp"))
        .include(&cpp_dir);

    if target_env == "msvc" {
        build
            .flag("/std:c++20")
            .flag("/O2")
            .flag("/arch:AVX2")
            .flag("/EHsc")
            .flag("/GR-");
    } else {
        build
            .flag("-std=c++20")
            .flag("-O3")
            .flag("-mavx2")
            .flag("-fno-exceptions")
            .flag("-fno-rtti");
    }
    build.compile("velo_vision");
}
