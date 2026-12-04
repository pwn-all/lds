//! chromiumoxide through the profile's CDP relay (feature cdp-example; tests/integration/test_sdks.py):
//! `cdp_title <profile id> <page url>` with LDS_URL and LDS_TOKEN prints the title of the profile's tab at that URL.

use chromiumoxide::Browser;
use futures::StreamExt;

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut argv = std::env::args().skip(1);
    let (id, url) = (argv.next().expect("profile id"), argv.next().expect("page url"));
    let lds = lds_client::Client::from_env()?;
    let (browser, mut handler) = Browser::connect(lds.cdp_url(&id)).await?;
    let events = tokio::spawn(async move { while handler.next().await.is_some() {} });
    let mut title = None;
    for _ in 0..50 {
        for page in browser.pages().await? {
            if page.url().await?.as_deref() == Some(url.as_str()) {
                title = Some(page.evaluate("document.title").await?.into_value::<String>()?);
            }
        }
        if title.is_some() {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(100)).await;
    }
    println!("{}", title.ok_or("no tab at that URL")?);
    drop(browser); // disconnects the relay client; the profile's browser keeps running
    events.abort();
    Ok(())
}
