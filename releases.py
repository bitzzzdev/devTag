#!/usr/bin/env python3
"""Read product packages from GitHub Container Registry without a GitHub account."""

import argparse
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REGISTRY = "https://ghcr.io"
MIRRORS = ("xehhq", "bitzzzdev")
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
TITLE = "org.opencontainers.image.title"
REVISION = "org.opencontainers.image.revision"
PRODUCT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,149}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
MAX_METADATA = 1024 * 1024
MAX_ASSET = 512 * 1024 * 1024


class Unavailable(Exception):
    """A registry endpoint could not serve the request."""


class IntegrityError(Exception):
    """A response or package failed validation."""


class RegistryRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.username is not None:
            raise IntegrityError("registry redirect must use HTTPS")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urlsplit(req.full_url).netloc != target.netloc:
            redirected.remove_header("Authorization")
        return redirected


OPENER = build_opener(RegistryRedirect())


@contextmanager
def response(url, headers):
    """Retry busy endpoints with bounded delays. Never print redirected URLs."""
    for attempt in range(3):
        delay = 2**attempt
        try:
            remote = OPENER.open(Request(url, headers=headers), timeout=20)
        except HTTPError as error:
            code = error.code
            if code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                error.close()
                raise Unavailable(f"HTTP {code}") from None
            hint = error.headers.get("Retry-After", "")
            error.close()
            if hint.isdecimal() and len(hint) < 5:
                delay = min(max(int(hint), delay), 15)
        except (URLError, TimeoutError, OSError, http.client.HTTPException):
            if attempt == 2:
                raise Unavailable("network request failed") from None
        else:
            with remote:
                yield remote
            return
        time.sleep(delay)


def sha256(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def parse_json(raw):
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError):
        raise IntegrityError("invalid registry JSON") from None
    if not isinstance(value, dict):
        raise IntegrityError("expected a registry JSON object")
    return value


def metadata(remote):
    raw = remote.read(MAX_METADATA + 1)
    if len(raw) > MAX_METADATA:
        raise IntegrityError("registry metadata exceeds the size limit")
    return raw


class Registry:
    def __init__(self, owner, product):
        package = f"{owner}/{product}-dist"
        self.url = f"{REGISTRY}/v2/{package}"
        query = urlencode({"service": "ghcr.io", "scope": f"repository:{package}:pull"})
        with response(f"{REGISTRY}/token?{query}", {}) as remote:
            token = parse_json(metadata(remote)).get("token")
        if not isinstance(token, str) or not token or "\n" in token or "\r" in token:
            raise IntegrityError("invalid registry read token")
        self.headers = {"Authorization": f"Bearer {token}"}

    def manifest(self, reference, revision):
        headers = {**self.headers, "Accept": MANIFEST_TYPE}
        with response(f"{self.url}/manifests/{reference}", headers) as remote:
            raw = metadata(remote)
            reported_digest = remote.headers.get("Docker-Content-Digest")
        digest = sha256(raw)
        if reported_digest and reported_digest != digest:
            raise IntegrityError("registry manifest digest mismatch")
        if DIGEST.fullmatch(reference) and reference != digest:
            raise IntegrityError("manifest differs from the requested digest")
        document = parse_json(raw)
        if document.get("schemaVersion") != 2 or document.get("mediaType") != MANIFEST_TYPE:
            raise IntegrityError("expected an OCI image manifest")
        annotations = document.get("annotations")
        source = annotations.get(REVISION) if isinstance(annotations, dict) else None
        if not isinstance(source, str) or not SHA.fullmatch(source):
            raise IntegrityError("manifest is missing a valid source revision")
        if revision and revision != source:
            raise IntegrityError("manifest source revision differs from the requested commit")
        layers = document.get("layers")
        if not isinstance(layers, list) or not layers:
            raise IntegrityError("manifest has no file layers")
        files = {}
        for layer in layers:
            if not isinstance(layer, dict):
                raise IntegrityError("invalid OCI file layer")
            attributes = layer.get("annotations")
            name = attributes.get(TITLE) if isinstance(attributes, dict) else None
            size = layer.get("size")
            file_digest = layer.get("digest")
            if not isinstance(name, str) or not ASSET.fullmatch(name) or name in files:
                raise IntegrityError("manifest has an invalid or duplicate file name")
            if type(size) is not int or not 0 < size <= MAX_ASSET:
                raise IntegrityError(f"invalid size for {name}")
            if not isinstance(file_digest, str) or not DIGEST.fullmatch(file_digest):
                raise IntegrityError(f"invalid digest for {name}")
            files[name] = (file_digest, size)
        return digest, source, files

    def download(self, name, descriptor, target):
        digest, expected_size = descriptor
        checksum = hashlib.sha256()
        count = 0
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                try:
                    with response(f"{self.url}/blobs/{digest}", self.headers) as remote:
                        while chunk := remote.read(1024 * 1024):
                            count += len(chunk)
                            if count > expected_size:
                                raise IntegrityError(f"size mismatch for {name}")
                            checksum.update(chunk)
                            stream.write(chunk)
                except (http.client.HTTPException, TimeoutError, URLError):
                    raise Unavailable("download was interrupted") from None
                if count != expected_size or "sha256:" + checksum.hexdigest() != digest:
                    raise IntegrityError(f"checksum or size mismatch for {name}")
                stream.close()
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)


def select(args):
    errors = []
    for owner in args.owner or MIRRORS:
        try:
            registry = Registry(owner, args.product)
            digest, revision, files = registry.manifest(args.reference, args.revision)
            if args.command == "list":
                print(json.dumps({
                    "registry": f"ghcr.io/{owner}/{args.product}-dist",
                    "digest": digest,
                    "revision": revision,
                    "assets": sorted(files),
                }))
                return
            for name in args.asset:
                if name not in files:
                    raise IntegrityError(f"package does not contain {name}")
            if args.output:
                name = args.asset[0]
                registry.download(name, files[name], args.output)
            else:
                args.directory.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=args.directory) as temporary:
                    staging = Path(temporary)
                    for name in args.asset:
                        registry.download(name, files[name], staging / name)
                    for name in args.asset:
                        (staging / name).replace(args.directory / name)
            return
        except Unavailable as error:
            errors.append(f"{owner} ({error})")
    raise Unavailable("package could not be read from " + ", ".join(errors))


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    for command in ("list", "fetch"):
        action = commands.add_parser(command)
        action.add_argument("--product", required=True)
        action.add_argument("--owner", choices=MIRRORS, action="append", help="restrict registry fallback")
        reference = action.add_mutually_exclusive_group(required=True)
        reference.add_argument("--revision")
        reference.add_argument("--channel", choices=("dev", "pre-prod", "prod"))
        reference.add_argument("--digest")
        if command == "fetch":
            action.add_argument("--asset", required=True, action="append")
            destination = action.add_mutually_exclusive_group(required=True)
            destination.add_argument("--output", type=Path)
            destination.add_argument("--directory", type=Path)
    return root


def main():
    root = parser()
    args = root.parse_args()
    if not PRODUCT.fullmatch(args.product) or len(args.product) > 48:
        root.error("invalid product name")
    if args.revision and not SHA.fullmatch(args.revision):
        root.error("--revision requires a full lowercase Git commit SHA")
    if args.digest and not DIGEST.fullmatch(args.digest):
        root.error("--digest requires sha256 followed by 64 lowercase hex digits")
    if args.command == "fetch":
        if len(args.asset) != len(set(args.asset)) or any(not ASSET.fullmatch(name) for name in args.asset):
            root.error("asset names must be valid and unique")
        if args.output and len(args.asset) != 1:
            root.error("--output is for a single asset. Use --directory for multiple assets.")
    args.reference = (
        f"sha-{args.revision}" if args.revision else args.digest or f"channel-{args.channel}"
    )
    try:
        select(args)
    except (Unavailable, IntegrityError, OSError, http.client.HTTPException) as error:
        print(f"release download failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
