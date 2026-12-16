"""Create-only GitHub transport for the private notes inbox. No discovery or retries."""
import base64
import hashlib
import http.client
import json
import re
import ssl
from contextlib import suppress

BRANCH = "main"
MAX_RESPONSE = 8 * 1024 * 1024
PATH = re.compile(r"incoming/v1/[0-9a-f]{24}/[A-Za-z0-9][A-Za-z0-9_-]{0,39}/"
                  r"[0-9a-f]{24}/[0-9]{4}-[0-9]{2}-[0-9]{2}/CX-[0-9a-f]{20}/r[1-9][0-9]{0,8}\.json")


class DeliveryError(RuntimeError):
    pass


def connect():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    return http.client.HTTPSConnection("api.github.com", timeout=20, context=context)


def blob_id(raw):
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest()


class Inbox:
    def __init__(self, provider, connection=connect, *, destination):
        repo, repo_id, owner_id = destination
        if (not isinstance(repo, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", repo)
                or any(type(number) is not int or number <= 0 for number in (repo_id, owner_id))):
            raise DeliveryError("Missing or invalid private inbox identity")
        self.destination = (repo, repo_id, owner_id)
        self.provider = provider
        self.connection = connection

    def _request(self, suffix, *, body=None, guard=None):
        conn = None
        try:
            token = self.provider()
            if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,4096}", token):
                raise ValueError()
            conn = self.connection()
            conn.debuglevel = 0
            headers = {"Authorization": "Bearer " + token, "User-Agent": "project-monitor-sender",
                       "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
            if body is not None:
                headers["Content-Type"] = "application/json"
                guard()
            conn.request("GET" if body is None else "PUT", f"/repos/{self.destination[0]}{suffix}",
                         body=body, headers=headers)
            response = conn.getresponse()
            if response.status != (200 if body is None else 201):
                raise ValueError()
            data = response.read(MAX_RESPONSE + 1)
            if len(data) <= MAX_RESPONSE:
                obj = json.loads(data)
                if isinstance(obj, dict):
                    return obj
        except Exception:
            pass
        finally:
            if conn is not None:
                with suppress(Exception):
                    conn.close()
        raise DeliveryError("GitHub request unavailable or unconfirmed")

    def _verify(self):
        repo = self._request("")
        owner = repo.get("owner")
        name, repo_id, owner_id = self.destination
        if (not isinstance(owner, dict) or owner.get("id") != owner_id or owner.get("type") != "User"
                or owner.get("login") != name.split("/")[0] or repo.get("id") != repo_id
                or repo.get("full_name") != name or repo.get("default_branch") != BRANCH
                or repo.get("private") is not True or repo.get("visibility") != "private"
                or any(repo.get(key) is not False for key in ("archived", "fork", "disabled"))):
            raise DeliveryError("GitHub inbox identity or privacy mismatch")

    def _lookup(self, path):
        # A missing file is safe to create only in a complete tree without links or aliases.
        tree = self._request(f"/git/trees/{BRANCH}?recursive=1")
        if tree.get("truncated") is not False or not isinstance(tree.get("tree"), list):
            raise DeliveryError("Incomplete GitHub tree")
        seen = set()
        sha = None
        for entry in tree["tree"]:
            key = entry.get("path") if isinstance(entry, dict) else None
            if not isinstance(key, str) or not key:
                raise DeliveryError("Malformed tree")
            if not (path + "/").casefold().startswith((key + "/").casefold()):
                continue
            kind, mode = ("blob", "100644") if key == path else ("tree", "040000")
            if (key in seen or not (path + "/").startswith(key + "/")
                    or entry.get("type") != kind or entry.get("mode") != mode):
                raise DeliveryError("Ambiguous or linked path")
            seen.add(key)
            if key == path:
                sha = entry.get("sha")
                if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{40}", sha):
                    raise DeliveryError("Invalid blob identity")
        return sha

    def deliver(self, path, data, guard, before_create):
        if not PATH.fullmatch(path) or not isinstance(data, bytes) or not 0 < len(data) <= 65536:
            raise ValueError("Invalid transfer")
        guard()
        self._verify()
        expected = blob_id(data)
        current = self._lookup(path)
        if current is None:
            body = json.dumps({"message": "Record structured note revision", "branch": BRANCH,
                               "content": base64.b64encode(data).decode("ascii")}).encode()
            self._verify()
            # Omitting sha makes overwriting an existing path impossible.
            result = self._request("/contents/" + path, body=body, guard=before_create)
            obj = result.get("content")
            if (not isinstance(obj, dict) or obj.get("sha") != expected
                    or obj.get("path") != path or obj.get("type") != "file"):
                raise DeliveryError("Unconfirmed create")
            current = self._lookup(path)
        if current != expected:
            raise DeliveryError("Conflicting revision")
        obj = self._request("/git/blobs/" + expected)
        if (obj.get("sha") != expected or obj.get("encoding") != "base64"
                or not isinstance(obj.get("content"), str)
                or base64.b64decode(obj["content"].replace("\n", ""), validate=True) != data):
            raise DeliveryError("Read-back failed")
        self._verify()
        guard()
        return expected
