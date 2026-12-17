import argparse
from contextlib import contextmanager
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request

import releases


REV = "ab" * 20
PAYLOAD = b"verified executable bytes"
ASSET = "example-linux-x86_64"


class Reply(io.BytesIO):
    def __init__(self, content, headers=None):
        super().__init__(content)
        self.headers = headers or {}


def fixture(payload=PAYLOAD, annotation=REV, name=ASSET):
    return {
        "schemaVersion": 2,
        "mediaType": releases.MANIFEST_TYPE,
        "annotations": {releases.REVISION: annotation},
        "layers": [{
            "annotations": {releases.TITLE: name},
            "digest": releases.sha256(payload),
            "size": len(payload),
        }],
    }


def stub_registry(document, payload):
    raw = json.dumps(document).encode()
    requests = []

    @contextmanager
    def request(url, headers):
        requests.append((url, headers))
        if "/token?" in url:
            yield Reply(b'{"token":"anonymous-test-credential"}')
        elif "/manifests/" in url:
            yield Reply(raw, {"Docker-Content-Digest": releases.sha256(raw)})
        else:
            yield Reply(payload)

    return request, requests


class ReleaseTests(unittest.TestCase):
    def test_fetches_verified_bytes(self):
        request, requests = stub_registry(fixture(), PAYLOAD)
        with patch.object(releases, "response", request), tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "bin" / "example"
            args = argparse.Namespace(
                product="demo", revision=REV, reference=f"sha-{REV}", owner=None,
                command="fetch", asset=[ASSET], output=target,
            )
            releases.select(args)
            self.assertEqual(target.read_bytes(), PAYLOAD)
            self.assertEqual(len(requests), 3)
            self.assertEqual(requests[0][1], {})
            self.assertIn("Bearer", requests[1][1]["Authorization"])

    def test_corruption_preserves_installed_file(self):
        request, _ = stub_registry(fixture(), b"x" * len(PAYLOAD))
        with patch.object(releases, "response", request), tempfile.TemporaryDirectory() as tmp:
            registry = releases.Registry("xehhq", "demo")
            _, _, assets = registry.manifest(f"sha-{REV}", REV)
            target = Path(tmp) / "example"
            target.write_bytes(b"installed")
            with self.assertRaisesRegex(releases.IntegrityError, "checksum"):
                registry.download(ASSET, assets[ASSET], target)
            self.assertEqual(target.read_bytes(), b"installed")
            self.assertEqual(list(Path(tmp).iterdir()), [target])

    def test_rejects_duplicate_layers_and_mismatched_revision(self):
        for variant, message in (("duplicate", "duplicate"), ("revision", "source revision"),
                                 ("path", "invalid")):
            with self.subTest(variant=variant):
                document = fixture()
                if variant == "duplicate":
                    document["layers"] *= 2
                if variant == "revision":
                    document["annotations"][releases.REVISION] = "01" * 20
                if variant == "path":
                    document["layers"][0]["annotations"][releases.TITLE] = "../name"
                request, _ = stub_registry(document, PAYLOAD)
                with patch.object(releases, "response", request):
                    registry = releases.Registry("xehhq", "demo")
                    with self.assertRaisesRegex(releases.IntegrityError, message):
                        registry.manifest(f"sha-{REV}", REV)

    def test_falls_back_when_registry_is_unavailable(self):
        request, requests = stub_registry(fixture(), PAYLOAD)
        attempts = []

        @contextmanager
        def unavailable_primary(url, headers):
            if "xehhq" in url:
                attempts.append(url)
                raise releases.Unavailable("HTTP 503")
            with request(url, headers) as remote:
                yield remote

        with patch.object(releases, "response", unavailable_primary), tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "file"
            releases.select(argparse.Namespace(
                product="demo", revision=REV, reference=f"sha-{REV}", owner=None,
                command="fetch", asset=[ASSET], output=output,
            ))
            self.assertTrue(attempts)
            self.assertTrue(any("bitzzzdev" in url for url, _ in requests))
            self.assertEqual(output.read_bytes(), PAYLOAD)

    def test_redirect_never_sends_bearer_to_blob_host(self):
        request = Request("https://ghcr.io/blob", headers={"Authorization": "Bearer fake"})
        handler = releases.RegistryRedirect()
        redirected = handler.redirect_request(request, None, 302, "", {}, "https://cdn.example/blob")
        self.assertFalse(redirected.has_header("Authorization"))
        with self.assertRaises(releases.IntegrityError):
            handler.redirect_request(request, None, 302, "", {}, "http://cdn.example/blob")

    def test_manifest_can_be_pinned_by_digest(self):
        document = fixture()
        request, _ = stub_registry(document, PAYLOAD)
        expected = "sha256:" + hashlib.sha256(json.dumps(document).encode()).hexdigest()
        with patch.object(releases, "response", request):
            registry = releases.Registry("xehhq", "demo")
            self.assertEqual(registry.manifest(expected, None)[0], expected)
            with self.assertRaisesRegex(releases.IntegrityError, "digest"):
                registry.manifest("sha256:" + "0" * 64, None)


if __name__ == "__main__":
    unittest.main()
