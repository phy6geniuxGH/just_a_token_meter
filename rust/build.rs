// Embeds assets/token_meter.ico as the Windows .exe resource icon, so Explorer, the taskbar
// pin and shortcuts show the Token Meter icon for the binary itself. No-op on other targets.
fn main() {
    let ico = "../assets/token_meter.ico";
    println!("cargo:rerun-if-changed={ico}");
    println!("cargo:rerun-if-changed=build.rs");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        let mut res = winresource::WindowsResource::new();
        res.set_icon(ico);
        if let Err(e) = res.compile() {
            panic!("failed to embed the Windows icon resource: {e}");
        }
    }
}
