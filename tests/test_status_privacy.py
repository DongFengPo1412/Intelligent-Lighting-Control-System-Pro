"""Use synthetic identities and an in-memory gateway for both service paths."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp.test_utils import make_mocked_request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pc-agent-vision"))
import access_control
import web_server
import wifi_gateway


class StatusPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_is_credential_free_for_all_allowed_roles(self):
        secret = "synthetic-admin-" * 3
        gateway = SimpleNamespace(
            request=lambda *_: {"status": "ok", "mode": 17},
            get_status=lambda: {"wifi_online": True},
        )
        roles = (
            # Name, local, trusted subnet, LAN enabled, paired, status allowed
            ("loopback", True, False, False, False, True),
            ("paired", False, False, False, True, True),
            ("hotspot", False, True, True, False, True),
            ("other", False, False, True, False, False),
            ("locked", False, True, False, False, False),
        )
        for port in ("FAKE", "SIMULATION"):
            controller = SimpleNamespace(port=port, is_connected=False, status=lambda: {})
            agent = SimpleNamespace(last_model_error=None, last_translation_error=None)
            with patch.multiple(web_server, controller=controller, agent=agent, listener=None, voice=None), \
                    patch.object(web_server, "get_local_ip", return_value="127.0.0.1"), \
                    patch.object(wifi_gateway, "get_wifi_gateway", return_value=gateway):
                for name, local, trusted, enabled, paired, allowed in roles:
                    policy = access_control.AccessPolicy(token=secret, trust_private=enabled)
                    headers = {"Authorization": "Bearer " + secret} if paired else {}
                    with self.subTest(port=port, role=name), \
                            patch.object(policy, "local", return_value=local), \
                            patch.object(policy, "is_trusted_peer", return_value=trusted):
                        def request(path, method="GET"):
                            return make_mocked_request(
                                method, path, headers=headers, app={"access_policy": policy}
                            )

                        req = request("/api/status")
                        self.assertEqual(policy.has_admin_auth(req), local or paired)
                        self.assertEqual(policy.authorized(request("/api/brightness", "POST")), allowed)
                        self.assertEqual(policy.authorized(request("/api/pro/memory")), local or paired)
                        self.assertEqual(policy.authorized(request("/api/pro/camera/frame")), local or paired)
                        response = await access_control.access_middleware(req, web_server.handle_status)
                        self.assertEqual(response.status, 200 if allowed else 401)
                        self.assertNotIn("pairing_token", json.loads(response.text))
                        self.assertNotIn(secret, response.text)
                        self.assertFalse(response.cookies)

    def test_generated_key_upgrade_leaves_previous_file_unused(self):
        old = "synthetic-legacy-" * 3
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, KURISU_DATA_DIR=folder, KURISU_ACCESS_TOKEN=""):
            previous = Path(folder) / "web-access-token"
            previous.write_text(old, encoding="ascii")
            current = access_control.load_access_token()
            self.assertNotEqual(current, old)
            self.assertEqual(previous.read_text(encoding="ascii"), old)
            self.assertEqual(current, access_control.load_access_token())
            policy = access_control.AccessPolicy()
            for credential, valid in ((old, False), (current, True)):
                req = make_mocked_request("GET", "/api/pro/memory", headers={
                    "Cookie": "kurisu_session=" + credential,
                })
                self.assertEqual(policy.has_admin_auth(req), valid)
            configured = "synthetic-override-" * 3
            with patch.dict(os.environ, KURISU_ACCESS_TOKEN=configured):
                self.assertEqual(access_control.load_access_token(), configured)

    def test_phone_permission_is_restricted_to_its_session_and_peer(self):
        policy = access_control.AccessPolicy(token="test-admin-" * 4, trust_private=True)
        peer = "192.0.2.1"
        capability = policy.issue_vision_capability("session-a", peer)
        request = SimpleNamespace(
            path="/api/pro/calibrate", method="POST", remote=peer, query={}, cookies={},
            headers={"X-Vision-Token": capability, "X-Vision-Session": "session-a"},
        )
        with patch.object(policy, "is_trusted_peer", return_value=True):
            self.assertFalse(policy.has_admin_auth(request))
            self.assertTrue(policy.authorized(request))
            request.path = "/api/pro/memory"
            self.assertFalse(policy.authorized(request))
            request.path = "/api/pro/camera/frame"
            self.assertTrue(policy.authorized(request))
            request.remote = "192.0.2.2"
            self.assertFalse(policy.authorized(request))
            request.remote = peer
            request.headers["X-Vision-Session"] = "session-b"
            self.assertFalse(policy.authorized(request))
            request.headers["X-Vision-Session"] = "session-a"
            policy.revoke_vision_capability("session-a")
            self.assertFalse(policy.authorized(request))
