//! lds-client: the Local Device Studio API from Rust.
//!
//! ```no_run
//! let lds = lds_client::Client::from_env()?; // LDS_URL (default http://127.0.0.1:8765), LDS_TOKEN or LDS_TOKEN_FILE
//! let id = lds.profiles()?[0]["id"].as_str().unwrap().to_string();
//! lds.start(&id, true)?;
//! lds.navigate(&id, "http://127.0.0.1:8000/")?;
//! println!("{}", lds.snapshot(&id)?["text"]);
//! lds.click(&id, serde_json::json!({"role": "link", "name": "More information"}))?;
//! # Ok::<(), lds_client::LdsError>(())
//! ```
//!
//! The same surface as the Python (sdk/python) and Node (sdk/node) clients. The agent's tools need a profile with
//! Automation enabled in LDS. click, type, press and scroll act as a person on the profile's device by default (input
//! "natural", the result's `duration_ms` says how long it took); [`Client::tool`] with `"input": "instant"` sends the
//! events at once: `lds.tool(&id, "type", json!({"text": "hello", "input": "instant"}))`.

use serde_json::{json, Value};
use std::time::{Duration, Instant};
use std::{env, fmt, fs, thread};

pub const DEFAULT_URL: &str = "http://127.0.0.1:8765";
const JOB_DONE: [&str; 4] = ["succeeded", "failed", "cancelled", "interrupted"];
const BODY_LIMIT: u64 = 64 * 1024 * 1024;

/// An error answer of LDS (`{code, message, hint, correlation_id}` with the HTTP status), or no answer (status 0).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LdsError {
    pub code: String,
    pub message: String,
    pub hint: Option<String>,
    pub status: u16,
    pub correlation_id: Option<String>,
}

impl LdsError {
    fn new(code: &str, message: impl Into<String>) -> Self {
        LdsError { code: code.into(), message: message.into(), hint: None, status: 0, correlation_id: None }
    }
}

impl fmt::Display for LdsError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} {}: {}", self.status, self.code, self.message)?;
        if let Some(hint) = &self.hint {
            write!(f, " (hint: {hint})")?;
        }
        Ok(())
    }
}

impl std::error::Error for LdsError {}

pub type Result<T> = std::result::Result<T, LdsError>;

/// Percent-encoding of one path segment or query value (everything but RFC 3986's unreserved characters).
pub fn encode(part: &str) -> String {
    part.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'.' | b'_' | b'~' => (b as char).to_string(),
            _ => format!("%{b:02X}"),
        })
        .collect()
}

fn base64_decode(s: &str) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(s.len() * 3 / 4);
    let (mut acc, mut bits) = (0u32, 0u32);
    for c in s.bytes().filter(|c| !c.is_ascii_whitespace() && *c != b'=') {
        let v = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => return Err(LdsError::new("bad_answer", "the screenshot is not base64")),
        };
        acc = (acc << 6) | u32::from(v);
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    Ok(out)
}

/// Drops the arguments that are null, as the other clients do with absent ones.
fn args(v: Value) -> Value {
    match v {
        Value::Object(m) => Value::Object(m.into_iter().filter(|(_, v)| !v.is_null()).collect()),
        other => other,
    }
}

pub struct Client {
    pub url: String,
    token: String,
    agent: ureq::Agent,
}

impl Client {
    /// `url`, `token` and `token_file` override LDS_URL, LDS_TOKEN and LDS_TOKEN_FILE.
    pub fn new(url: Option<&str>, token: Option<&str>, token_file: Option<&str>) -> Result<Self> {
        let url = url.map(str::to_string).or_else(|| env::var("LDS_URL").ok()).unwrap_or_else(|| DEFAULT_URL.into());
        let url = url.trim_end_matches('/').to_string();
        if !(url.starts_with("http://") || url.starts_with("https://")) {
            return Err(LdsError::new("bad_url", format!("{url}: LDS's URL starts with http:// or https://")));
        }
        let file = token_file.map(str::to_string).or_else(|| env::var("LDS_TOKEN_FILE").ok());
        let token = match token.map(str::to_string).or_else(|| env::var("LDS_TOKEN").ok()) {
            Some(t) => t,
            None => match file {
                Some(f) => fs::read_to_string(&f)
                    .map_err(|e| LdsError::new("no_token", format!("{f}: {e}")))?
                    .trim()
                    .to_string(),
                None => String::new(),
            },
        };
        if token.is_empty() {
            return Err(LdsError::new("no_token", "set LDS_TOKEN or LDS_TOKEN_FILE, or pass a token or token file"));
        }
        let agent = ureq::Agent::config_builder()
            .timeout_global(Some(Duration::from_secs(150))) // past the server's longest wait (120 s)
            .http_status_as_error(false)
            .build()
            .into();
        Ok(Client { url, token, agent })
    }

    pub fn from_env() -> Result<Self> {
        Self::new(None, None, None)
    }

    pub fn token(&self) -> &str {
        &self.token
    }

    /// One call of the REST API (`/api/v1/<path>`): the answer's JSON (null when empty), or LdsError.
    pub fn request(&self, method: &str, path: &str, body: Option<&Value>, query: &[(&str, &str)]) -> Result<Value> {
        let mut url = format!("{}/api/v1/{}", self.url, path.trim_start_matches('/'));
        if !query.is_empty() {
            let q: Vec<String> = query.iter().map(|(k, v)| format!("{}={}", encode(k), encode(v))).collect();
            url = format!("{url}?{}", q.join("&"));
        }
        let auth = format!("Bearer {}", self.token);
        let sent = match method {
            "GET" => self.agent.get(&url).header("Authorization", &auth).header("Accept", "application/json").call(),
            "DELETE" => self.agent.delete(&url).header("Authorization", &auth).call(),
            "POST" | "PUT" | "PATCH" => {
                let rb = match method {
                    "POST" => self.agent.post(&url),
                    "PUT" => self.agent.put(&url),
                    _ => self.agent.patch(&url),
                };
                let rb = rb.header("Authorization", &auth).header("Accept", "application/json");
                match body {
                    Some(b) => rb.content_type("application/json").send(b.to_string()),
                    None => rb.send_empty(),
                }
            }
            other => return Err(LdsError::new("bad_method", format!("no HTTP method {other}"))),
        };
        let mut resp = sent.map_err(|e| LdsError::new("unreachable", format!("cannot reach LDS at {}: {e}", self.url)))?;
        let status = resp.status().as_u16();
        let cid = resp.headers().get("x-correlation-id").and_then(|v| v.to_str().ok()).map(str::to_string);
        let raw = resp
            .body_mut()
            .with_config()
            .limit(BODY_LIMIT)
            .read_to_string()
            .map_err(|e| LdsError::new("unreachable", format!("LDS's answer broke off: {e}")))?;
        if status >= 400 {
            let err: Value = serde_json::from_str(&raw).unwrap_or_else(|_| json!({"message": raw.chars().take(500).collect::<String>()}));
            let s = |k: &str| err.get(k).and_then(Value::as_str).map(str::to_string);
            return Err(LdsError {
                code: s("code").unwrap_or_else(|| "http_error".into()),
                message: s("message").unwrap_or_default(),
                hint: s("hint"),
                status,
                correlation_id: s("correlation_id").or(cid),
            });
        }
        if raw.is_empty() {
            return Ok(Value::Null);
        }
        serde_json::from_str(&raw).map_err(|e| LdsError::new("bad_answer", format!("LDS's answer is not JSON: {e}")))
    }

    // ---- profiles ----
    pub fn profiles(&self) -> Result<Vec<Value>> {
        let page = self.request("GET", "profiles", None, &[])?;
        Ok(page["items"].as_array().cloned().unwrap_or_default())
    }

    pub fn profile(&self, id: &str) -> Result<Value> {
        self.request("GET", &format!("profiles/{}", encode(id)), None, &[])
    }

    pub fn start(&self, id: &str, wait: bool) -> Result<Value> {
        let wait = if wait { "true" } else { "false" };
        self.request("POST", &format!("profiles/{}/start", encode(id)), None, &[("wait", wait)])
    }

    pub fn stop(&self, id: &str) -> Result<Value> {
        self.request("POST", &format!("profiles/{}/stop", encode(id)), None, &[])
    }

    pub fn runtime(&self, id: &str) -> Result<Value> {
        self.request("GET", &format!("profiles/{}/runtime", encode(id)), None, &[])
    }

    // ---- the agent's tools ----
    /// Any tool (POST /profiles/{id}/agent/{name}); null arguments are not sent.
    pub fn tool(&self, id: &str, name: &str, arguments: Value) -> Result<Value> {
        let path = format!("profiles/{}/agent/{}", encode(id), encode(name));
        self.request("POST", &path, Some(&args(arguments)), &[])
    }

    pub fn tabs(&self, id: &str) -> Result<Vec<Value>> {
        Ok(self.tool(id, "tabs", json!({}))?["tabs"].as_array().cloned().unwrap_or_default())
    }

    pub fn open(&self, id: &str, url: &str) -> Result<Value> {
        self.tool(id, "open", json!({ "url": url }))
    }

    pub fn navigate(&self, id: &str, url: &str) -> Result<Value> {
        self.tool(id, "navigate", json!({ "url": url }))
    }

    pub fn snapshot(&self, id: &str) -> Result<Value> {
        self.tool(id, "snapshot", json!({}))
    }

    pub fn page_connection(&self, id: &str, target_id: Option<&str>) -> Result<Value> {
        self.tool(id, "page_connection", json!({ "target_id": target_id }))
    }

    /// The viewport as JPEG bytes.
    pub fn screenshot(&self, id: &str) -> Result<Vec<u8>> {
        base64_decode(self.tool(id, "screenshot", json!({}))?["data"].as_str().unwrap_or(""))
    }

    pub fn click(&self, id: &str, target: Value) -> Result<Value> {
        self.tool(id, "click", json!({ "target": target }))
    }

    /// The tool `type` (a Rust keyword).
    pub fn type_text(&self, id: &str, text: &str, target: Option<Value>) -> Result<Value> {
        self.tool(id, "type", json!({ "text": text, "target": target }))
    }

    pub fn press(&self, id: &str, key: &str) -> Result<Value> {
        self.tool(id, "press", json!({ "key": key }))
    }

    pub fn scroll(&self, id: &str, dx: f64, dy: f64, target: Option<Value>) -> Result<Value> {
        self.tool(id, "scroll", json!({ "dx": dx, "dy": dy, "target": target }))
    }

    pub fn wait(&self, id: &str, target: Option<Value>, timeout_ms: u32) -> Result<Value> {
        self.tool(id, "wait", json!({ "target": target, "timeout_ms": timeout_ms }))
    }

    pub fn extract(&self, id: &str, target: Option<Value>) -> Result<Value> {
        self.tool(id, "extract", json!({ "target": target }))
    }

    pub fn locate(&self, id: &str, target: Value) -> Result<Value> {
        self.tool(id, "locate", json!({ "target": target }))
    }

    /// Ask a person to act in the live view; their answer (done or cancelled), calling again while the server waits.
    pub fn handoff(&self, id: &str, message: &str, timeout_s: u32) -> Result<Value> {
        loop {
            let res = self.tool(id, "handoff", json!({ "message": message, "timeout_s": timeout_s }))?;
            if res["status"] != "waiting" {
                return Ok(res);
            }
        }
    }

    // ---- flows and jobs ----
    pub fn run_flow(&self, flow_id: &str, profile_id: &str, vars: Option<Value>, rows: Option<Value>) -> Result<Value> {
        let body = args(json!({ "profile_id": profile_id, "vars": vars, "rows": rows }));
        self.request("POST", &format!("automation/flows/{}/run", encode(flow_id)), Some(&body), &[])
    }

    pub fn wait_job(&self, job_id: &str, timeout: Duration, poll: Duration) -> Result<Value> {
        let deadline = Instant::now() + timeout;
        loop {
            let job = self.request("GET", &format!("jobs/{}", encode(job_id)), None, &[])?;
            if JOB_DONE.contains(&job["status"].as_str().unwrap_or("")) {
                return Ok(job);
            }
            if Instant::now() > deadline {
                return Err(LdsError::new("timeout", format!("job {job_id} is still {}", job["status"])));
            }
            thread::sleep(poll);
        }
    }

    // ---- MCP, and function calling of OpenAI-compatible chat APIs ----
    /// One MCP request to POST /api/v1/mcp (initialize, tools/list, tools/call): its result; an RPC error (an unknown
    /// tool, bad arguments) is LdsError mcp_error.
    pub fn mcp(&self, method: &str, params: Value) -> Result<Value> {
        let body = json!({"jsonrpc": "2.0", "id": 1, "method": method, "params": params});
        let mut out = self.request("POST", "mcp", Some(&body), &[])?;
        if let Some(e) = out.get("error") {
            return Err(LdsError::new("mcp_error", format!("{}: {}", e["code"], e["message"].as_str().unwrap_or(""))));
        }
        Ok(out["result"].take())
    }

    /// Every agent tool (MCP's tools/list; profile_id is one of the arguments) as OpenAI's function-calling format has
    /// it, for chat APIs that take it: DeepSeek, Qwen on Alibaba Model Studio, vLLM, Ollama. The schemas stay as MCP
    /// gives them (JSON Schema with $defs and anyOf): for the APIs' default, non-strict mode.
    pub fn openai_tools(&self) -> Result<Vec<Value>> {
        let list = self.mcp("tools/list", json!({}))?;
        let tools = list["tools"].as_array().cloned().unwrap_or_default();
        Ok(tools
            .iter()
            .map(|t| {
                json!({"type": "function",
                       "function": {"name": t["name"], "description": t["description"], "parameters": t["inputSchema"]}})
            })
            .collect())
    }

    /// Run a tool as MCP's tools/call does: {"content": [text and image blocks], "isError": ...}. A tool that fails (no
    /// such element, a stopped profile) is a result with isError for the model to read, not LdsError.
    pub fn call_tool(&self, name: &str, arguments: Value) -> Result<Value> {
        self.mcp("tools/call", json!({"name": name, "arguments": arguments}))
    }

    // ---- CDP ----
    /// The CDP relay of a profile with Automation on and a full API token, for chromiumoxide `Browser::connect`, Playwright
    /// connectOverCDP or Puppeteer connect.
    pub fn cdp_url(&self, id: &str) -> String {
        let ws = self.url.replacen("http", "ws", 1);
        format!("{ws}/api/v1/profiles/{}/cdp?token={}", encode(id), encode(&self.token))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_and_encode() {
        assert_eq!(base64_decode("/9gB").unwrap(), vec![0xff, 0xd8, 0x01]);
        assert_eq!(base64_decode("aGk=").unwrap(), b"hi");
        assert_eq!(encode("p 1/x+é"), "p%201%2Fx%2B%C3%A9");
        assert_eq!(args(json!({"a": null, "b": 1})), json!({"b": 1}));
    }
}
