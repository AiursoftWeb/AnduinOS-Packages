fn main() {
    let lt = pkg_config::Config::new()
        .atleast_version("2.0")
        .cargo_metadata(false)
        .probe("libtorrent-rasterbar")
        .expect("libtorrent-rasterbar >= 2.0 must be installed via pkg-config");

    let mut build = cxx_build::bridge("src/bridge.rs");
    build
        .file("cxx/engine_bridge.cpp")
        .include("include")
        .std("c++20")
        .flag_if_supported("-Wno-deprecated-declarations");

    for path in &lt.include_paths {
        // Avoid passing -I/usr/include explicitly; native g++ searches it by default,
        // while cross-compilers must keep their target sysroot headers ahead of /usr/include.
        if path != std::path::Path::new("/usr/include") {
            build.include(path);
        }
    }
    for (k, v) in &lt.defines {
        if let Some(val) = v {
            build.define(k, Some(val.as_str()));
        } else {
            build.define(k, None);
        }
    }

    build.compile("anduinos_torrent_engine_cxx");

    // Emit dynamic link flags AFTER our static C++ bridge library for GNU ld ordering.
    pkg_config::Config::new()
        .atleast_version("2.0")
        .probe("libtorrent-rasterbar")
        .expect("libtorrent-rasterbar >= 2.0 must be installed via pkg-config");

    println!("cargo:rerun-if-changed=src/bridge.rs");
    println!("cargo:rerun-if-changed=include/engine_bridge.hpp");
    println!("cargo:rerun-if-changed=cxx/engine_bridge.cpp");
}
