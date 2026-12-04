//! The live check of tests/integration/test_sdks.py: `live <profile id> <stand url>` with LDS_URL and LDS_TOKEN; prints
//! one JSON line of what it saw.

use lds_client::Client;
use serde_json::json;

fn main() -> Result<(), lds_client::LdsError> {
    let mut argv = std::env::args().skip(1);
    let (id, stand) = (argv.next().expect("profile id"), argv.next().expect("stand url"));
    let lds = Client::from_env()?;
    let nav = lds.navigate(&id, &stand)?;
    let snap = lds.snapshot(&id)?;
    let connection = lds.page_connection(&id, None)?;
    let click = lds.click(&id, json!({"role": "button", "name": "Buy now", "exact": true}))?;
    let shot = lds.screenshot(&id)?;
    let err = lds.click(&id, json!({"css": "#covered"})).unwrap_err();
    let out = json!({
        "navigate": nav["status"], "title": snap["title"], "clicked": click["node"], "jpeg": shot.starts_with(&[0xff, 0xd8]),
        "http_status": connection["observation"]["http_status"],
        "error": {"code": err.code, "status": err.status}, "profiles": lds.profiles()?.len(),
    });
    println!("{out}");
    Ok(())
}
