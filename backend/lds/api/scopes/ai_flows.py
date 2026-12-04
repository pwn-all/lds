"""The flow routes of an automation token: reading flows, runs and modules, and running a saved flow. The
run's handler refuses a profile without Automation enabled (lds.automation.flows.submit), and every step goes
through the agent's tools and their profile gate. Saving or deleting flows and modules is full scope only."""

from lds.api.scopes import Check, Route

A = "/api/v1/automation"
AUTOMATION: dict[Route, Check | None] = {
    ("GET", f"{A}/flows"): None,
    ("GET", f"{A}/flows/{{flow_id}}"): None,
    ("POST", f"{A}/flows/{{flow_id}}/run"): None,  # the body's profile is checked by the handler
    ("GET", f"{A}/runs/{{job_id}}/{{file}}"): None,
    ("GET", f"{A}/modules"): None,
    ("GET", "/api/v1/jobs/{job_id}"): None,
    ("POST", "/api/v1/jobs/{job_id}/cancel"): None,
}
