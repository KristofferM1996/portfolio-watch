"""A small client for the Fabric REST API. It borrows the login of the Azure CLI, so that no
key has to be stored."""

import base64
import json
import shutil
import subprocess
import time
import urllib.error
import urllib.request

ROOT = "https://api.fabric.microsoft.com/v1"
WORKSPACE = "Portfolio Watch"
CONNECTION = "portfolio-watch-history"
LONGEST_WAIT = 30 * 60  # seconds


class FabricError(Exception):
    pass


def encode(content: str | dict) -> str:
    text = content if isinstance(content, str) else json.dumps(content)
    return base64.b64encode(text.encode()).decode()


class Fabric:
    def __init__(self):
        program = shutil.which("az")
        if program is None:
            raise SystemExit("Install the Azure CLI first, and log in with az login")
        command = [program, "account", "get-access-token", "--query", "accessToken"]
        command += ["--resource", "https://api.fabric.microsoft.com", "-o", "tsv"]
        answer = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
        if answer.returncode:
            raise SystemExit("Log in first: az login --allow-no-subscriptions")
        self._token = answer.stdout.strip()

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        """One request. Waits if Fabric says that the work goes on in the background."""
        url = path if path.startswith(ROOT) else ROOT + path
        status, headers, data = self._send(method, url, body)
        if status != 202 or not headers.get("Location"):
            return data
        follow, seconds = headers["Location"], headers.get("Retry-After", "")
        seconds = min(int(seconds), 10) if seconds.isdigit() else 5  # it can also be a date
        give_up = time.monotonic() + LONGEST_WAIT
        while time.monotonic() < give_up:
            time.sleep(seconds)
            _, headers, data = self._send("GET", follow, None)
            state = data.get("status")
            if state in ("Succeeded", "Completed"):
                if "/operations/" in follow and headers.get("Location"):
                    return self._send("GET", headers["Location"], None)[2]
                return data
            if state in ("Failed", "Cancelled", "Deduped"):
                raise FabricError(json.dumps(data.get("error") or data.get("failureReason")))
        raise FabricError(f"Fabric was not done after {LONGEST_WAIT // 60} minutes")

    def _send(self, method: str, url: str, body: dict | None):
        if not url.startswith("https://"):
            raise ValueError("only https is allowed")
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method)  # noqa: S310
        request.add_unredirected_header("Authorization", f"Bearer {self._token}")
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=100) as answer:  # noqa: S310
                text = answer.read()
                return answer.status, answer.headers, json.loads(text) if text.strip() else {}
        except urllib.error.HTTPError as error:
            # Only Fabric's own message. The request can hold a key and is never printed.
            try:
                reply = json.loads(error.read() or b"{}")
            except ValueError:  # a web page from something in front of Fabric
                raise FabricError(f"HTTP {error.code}, without an explanation") from None
            details = "; ".join(d.get("message", "") for d in reply.get("moreDetails", []))
            message = (
                f"HTTP {error.code} {reply.get('errorCode')}: {reply.get('message')} {details}"
            )
            raise FabricError(message) from None

    def find(self, path: str, name: str) -> dict | None:
        while path:  # long lists come in parts
            answer = self.call("GET", path)
            for item in answer["value"]:
                if item.get("displayName") == name:
                    return item
            path = answer.get("continuationUri")
        return None

    def workspace(self) -> str:
        """The workspace, on a capacity that is running. The old one may have been deleted."""
        capacities = self.call("GET", "/capacities")["value"]
        running = [c for c in capacities if c["sku"].startswith("F") and c["state"] == "Active"]
        if not running:
            raise SystemExit("There is no running Fabric capacity")
        capacity = {"capacityId": running[0]["id"]}
        found = self.find("/workspaces", WORKSPACE)
        if found is None:
            return self.call("POST", "/workspaces", {"displayName": WORKSPACE} | capacity)["id"]
        if found.get("capacityId") not in [c["id"] for c in running]:
            self.call("POST", f"/workspaces/{found['id']}/assignToCapacity", capacity)
            path = f"/workspaces/{found['id']}"
            give_up = time.monotonic() + LONGEST_WAIT
            while self.call("GET", path).get("capacityAssignmentProgress") == "InProgress":
                if time.monotonic() > give_up:
                    raise FabricError("The workspace did not get its capacity")
                time.sleep(3)
        return found["id"]

    def item(self, workspace: str, kind: str, name: str, parts: dict, **extra) -> str:
        """Create an item, or replace the definition of the one that is there."""
        base = f"/workspaces/{workspace}/{kind}"
        definition = {
            "parts": [
                {"path": path, "payload": encode(content), "payloadType": "InlineBase64"}
                for path, content in parts.items()
            ]
        } | extra
        found = self.find(base, name)
        if found:
            self.call("POST", f"{base}/{found['id']}/updateDefinition", {"definition": definition})
            return found["id"]
        self.call("POST", base, {"displayName": name, "definition": definition})
        return self.find(base, name)["id"]
