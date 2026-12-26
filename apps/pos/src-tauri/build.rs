fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    #[cfg(feature = "tauri-app")]
    tauri_build::build();
}
