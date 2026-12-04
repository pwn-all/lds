//! lds-client against a stub HTTP server on std's TcpListener: headers, paths, bodies, errors, cdp_url.

use lds_client::{Client, LdsError};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone)]
struct Seen {
    method: String,
    path: String,
    auth: String,
    body: Value,
}

fn stub() -> (String, Arc<Mutex<Vec<Seen>>>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let seen: Arc<Mutex<Vec<Seen>>> = Arc::default();
    let log = seen.clone();
    thread::spawn(move || {
        for conn in listener.incoming() {
            let mut conn = conn.unwrap();
            let mut reader = BufReader::new(conn.try_clone().unwrap());
            let mut line = String::new();
            reader.read_line(&mut line).unwrap();
            let mut parts = line.split_whitespace();
            let (method, path) = (parts.next().unwrap().to_string(), parts.next().unwrap().to_string());
            let (mut auth, mut length) = (String::new(), 0usize);
            loop {
                let mut h = String::new();
                reader.read_line(&mut h).unwrap();
                if h.trim().is_empty() {
                    break;
                }
                let (k, v) = h.split_once(':').unwrap();
                match k.to_ascii_lowercase().as_str() {
                    "authorization" => auth = v.trim().to_string(),
                    "content-length" => length = v.trim().parse().unwrap(),
                    _ => {}
                }
            }
            let mut raw = vec![0; length];
            reader.read_exact(&mut raw).unwrap();
            let body = if raw.is_empty() { Value::Null } else { serde_json::from_slice(&raw).unwrap() };
            let mut log = log.lock().unwrap();
            log.push(Seen { method, path: path.clone(), auth, body: body.clone() });
            let count = |end: &str| log.iter().filter(|s| s.path.ends_with(end) || s.path.contains(end)).count();
            let (status, ctype, out, extra) = if path.ends_with("/agent/click") {
                (409, "application/json", json!({"code": "obscured", "message": "div#x covers button", "hint": "close it",
                                                 "correlation_id": "c-1"}).to_string(), "")
            } else if path.ends_with("/agent/screenshot") {
                (200, "application/json", json!({"mime": "image/jpeg", "data": "/9gB"}).to_string(), "")
            } else if path.ends_with("/agent/handoff") {
                let out = if count("/agent/handoff") < 3 { json!({"status": "waiting"}) } else { json!({"status": "done"}) };
                (200, "application/json", out.to_string(), "")
            } else if path.starts_with("/api/v1/jobs/") {
                let status = if count("/api/v1/jobs/") >= 2 { "succeeded" } else { "running" };
                (200, "application/json", json!({"id": "j1", "status": status}).to_string(), "")
            } else if path == "/api/v1/profiles" {
                (200, "application/json", json!({"items": [{"id": "p1"}], "total": 1}).to_string(), "")
            } else if path == "/api/v1/mcp" {
                let out = if body["params"]["name"] == "nope" {
                    json!({"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "unknown tool 'nope'"}})
                } else if body["method"] == "tools/list" {
                    json!({"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "click", "description": "Click.",
                                                                           "inputSchema": {"type": "object"}}]}})
                } else {
                    json!({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "{}"}], "isError": false}})
                };
                (200, "application/json", out.to_string(), "")
            } else if path.ends_with("/broken") {
                (502, "text/html", "<html>bad gateway</html>".to_string(), "X-Correlation-ID: c-2\r\n")
            } else {
                (200, "application/json", json!({"ok": true}).to_string(), "")
            };
            drop(log);
            let head = format!(
                "HTTP/1.1 {status} X\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\nConnection: close\r\n{extra}\r\n",
                out.len()
            );
            conn.write_all(head.as_bytes()).unwrap();
            conn.write_all(out.as_bytes()).unwrap();
        }
    });
    (url, seen)
}

#[test]
fn headers_paths_and_bodies() {
    let (url, seen) = stub();
    let lds = Client::new(Some(&url), Some("lds_tok/en+"), None).unwrap();
    assert_eq!(lds.profiles().unwrap(), vec![json!({"id": "p1"})]);
    lds.start("p 1/x", true).unwrap();
    lds.navigate("p1", "https://example.com/").unwrap();
    lds.type_text("p1", "hi", Some(json!({"css": "#q"}))).unwrap();
    lds.wait("p1", None, 10_000).unwrap();
    let got: Vec<(String, String, Value)> =
        seen.lock().unwrap().iter().map(|s| (s.method.clone(), s.path.clone(), s.body.clone())).collect();
    assert_eq!(
        got,
        vec![
            ("GET".into(), "/api/v1/profiles".into(), Value::Null),
            ("POST".into(), "/api/v1/profiles/p%201%2Fx/start?wait=true".into(), Value::Null),
            ("POST".into(), "/api/v1/profiles/p1/agent/navigate".into(), json!({"url": "https://example.com/"})),
            ("POST".into(), "/api/v1/profiles/p1/agent/type".into(), json!({"text": "hi", "target": {"css": "#q"}})),
            ("POST".into(), "/api/v1/profiles/p1/agent/wait".into(), json!({"timeout_ms": 10000})),
        ]
    );
    assert!(seen.lock().unwrap().iter().all(|s| s.auth == "Bearer lds_tok/en+"));
}

#[test]
fn an_error_answer_is_an_lds_error() {
    let (url, _seen) = stub();
    let lds = Client::new(Some(&url), Some("t"), None).unwrap();
    let e = lds.click("p1", json!({"css": "button"})).unwrap_err();
    assert_eq!(
        e,
        LdsError {
            code: "obscured".into(),
            message: "div#x covers button".into(),
            hint: Some("close it".into()),
            status: 409,
            correlation_id: Some("c-1".into()),
        }
    );
    assert!(e.to_string().starts_with("409 obscured"));
    let e = lds.request("GET", "broken", None, &[]).unwrap_err();
    assert_eq!((e.code.as_str(), e.status, e.correlation_id.as_deref()), ("http_error", 502, Some("c-2")));
    let e = Client::new(Some("http://127.0.0.1:1"), Some("t"), None).unwrap().profiles().unwrap_err();
    assert_eq!((e.code.as_str(), e.status), ("unreachable", 0));
    assert_eq!(Client::new(Some("ftp://x"), Some("t"), None).err().unwrap().code, "bad_url");
}

#[test]
fn screenshot_handoff_and_jobs() {
    let (url, seen) = stub();
    let lds = Client::new(Some(&url), Some("t"), None).unwrap();
    assert_eq!(lds.screenshot("p1").unwrap(), vec![0xff, 0xd8, 0x01]);
    assert_eq!(lds.handoff("p1", "log in please", 300).unwrap()["status"], "done");
    lds.run_flow("f 1", "p1", Some(json!({"q": "x"})), None).unwrap();
    {
        let seen = seen.lock().unwrap();
        assert_eq!(seen.iter().filter(|s| s.path.ends_with("/handoff")).count(), 3);
        let last = seen.last().unwrap();
        assert_eq!(last.path, "/api/v1/automation/flows/f%201/run");
        assert_eq!(last.body, json!({"profile_id": "p1", "vars": {"q": "x"}}));
    }
    let job = lds.wait_job("j1", Duration::from_secs(5), Duration::from_millis(10)).unwrap();
    assert_eq!(job["status"], "succeeded");
}

#[test]
fn token_file_and_cdp_url() {
    let dir = std::env::temp_dir().join(format!("lds-sdk-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let file = dir.join("token");
    std::fs::write(&file, "from-file\n").unwrap();
    let lds = Client::new(Some("http://127.0.0.1:8765/"), None, Some(file.to_str().unwrap())).unwrap();
    std::fs::remove_dir_all(&dir).unwrap();
    assert_eq!((lds.url.as_str(), lds.token()), ("http://127.0.0.1:8765", "from-file"));
    let lds = Client::new(Some("http://127.0.0.1:8765"), Some("lds_tok/en+"), None).unwrap();
    assert_eq!(lds.cdp_url("p1"), "ws://127.0.0.1:8765/api/v1/profiles/p1/cdp?token=lds_tok%2Fen%2B");
    let tls = Client::new(Some("https://lds.example"), Some("t"), None).unwrap();
    assert!(tls.cdp_url("p").starts_with("wss://lds.example/api/v1/"));
}

#[test]
fn openai_tools_and_call_tool_go_through_mcp() {
    let (url, seen) = stub();
    let lds = Client::new(Some(&url), Some("t"), None).unwrap();
    let tools = lds.openai_tools().unwrap();
    assert_eq!(tools, vec![json!({"type": "function", "function": {"name": "click", "description": "Click.",
                                                                    "parameters": {"type": "object"}}})]);
    let args = json!({"profile_id": "p1", "target": {"ref": 3}});
    assert_eq!(lds.call_tool("click", args.clone()).unwrap()["isError"], false);
    let last = seen.lock().unwrap().last().unwrap().body.clone();
    assert_eq!(last, json!({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "click", "arguments": args}}));
    let err = lds.call_tool("nope", json!({})).unwrap_err();
    assert_eq!((err.code.as_str(), err.message.as_str()), ("mcp_error", "-32602: unknown tool 'nope'"));
}
