#!/usr/bin/env python3
"""Build and publish the source revisions pinned by the release catalog."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

from releases import ASSET, DIGEST, MAX_ASSET, PRODUCT, REVISION, SHA

TARGET = "x86_64-unknown-linux-gnu"
ROOT = Path(__file__).resolve().parent
SOURCE = "org.opencontainers.image.source"
DEPENDENCIES = "dev.bitz.release.checkouts"
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


def run(*args, cwd=None, env=None, capture=False):
    return subprocess.run(
        args, cwd=cwd, env=env, check=True, text=True,
        stdout=subprocess.PIPE if capture else None,
    ).stdout


def inside(root, path):
    path = root / path
    if not path.resolve().is_relative_to(root.resolve()) or path == root:
        raise ValueError(f"path escapes the product checkout: {path.name}")
    return path


def checkout(destination, repository, revision):
    destination.mkdir(parents=True)
    run("git", "init", "-q", cwd=destination)
    run("git", "fetch", "--no-tags", "--depth=1", f"https://github.com/{repository}.git", revision,
        cwd=destination)
    run("git", "checkout", "--detach", "--quiet", "FETCH_HEAD", cwd=destination)
    if run("git", "rev-parse", "HEAD", cwd=destination, capture=True).strip() != revision:
        raise ValueError("Git checkout differs from the catalog revision")


def validate_product(slug, product):
    if not PRODUCT.fullmatch(slug) or len(slug) > 48:
        raise ValueError(f"invalid product slug: {slug}")
    if product["builder"] not in BUILDERS:
        raise ValueError(f"{slug} uses an unknown builder")
    for source in [product, *product.get("checkouts", [])]:
        if not REPOSITORY.fullmatch(source["repository"]) or not SHA.fullmatch(source["revision"]):
            raise ValueError(f"{slug} requires GitHub repositories and full source SHAs")
    names = [item["asset"] for item in product["binaries"]]
    if (not names or len(names) != len(set(names))
            or any(not ASSET.fullmatch(name) or name in {"LICENSE", "THIRD-PARTY-NOTICES.txt"}
                   for name in names)):
        raise ValueError(f"{slug} requires unique asset names")


def cargo_build(source, output, product):
    notices = {}
    for spec in product["binaries"]:
        manifest = inside(source, spec["manifest"])
        env = {**os.environ, "CARGO_TARGET_DIR": str(output.parent / "target")}
        lock = ("--locked", "--manifest-path", str(manifest))
        run("cargo", "test", *lock, "--target", TARGET, env=env)
        run("cargo", "build", "--release", *lock, "--target", TARGET, "--bin", spec["binary"], env=env)
        origin = Path(env["CARGO_TARGET_DIR"]) / TARGET / "release" / spec["binary"]
        if not 0 < origin.stat().st_size <= MAX_ASSET:
            raise ValueError(f"compiled binary outside size limits: {spec['asset']}")
        shutil.copyfile(origin, output / spec["asset"])
        packages = json.loads(run(
            "cargo", "metadata", *lock, "--format-version=1", "--filter-platform", TARGET,
            env=env, capture=True,
        ))["packages"]
        for package in packages:
            if package["source"] is None:
                continue
            base = Path(package["manifest_path"]).parent
            files = [
                item for item in sorted(base.iterdir())
                if item.is_file() and re.match(r"^(LICEN[CS]E|COPYING|NOTICE|COPYRIGHT)", item.name, re.I)
            ]
            if package["license_file"]:
                files.append(inside(base, package["license_file"]))
            key = f"{package['name']} {package['version']}"
            notices[key] = "\n\n".join([
                f"{key}\nLicense: {package['license'] or 'see license file'}\n"
                f"Source: {package['repository'] or 'https://crates.io/crates/' + package['name']}",
                *(f"{file.name}\n{file.read_text(encoding='utf-8', errors='replace')}"
                  for file in dict.fromkeys(files)),
            ])
    (output / "THIRD-PARTY-NOTICES.txt").write_text(
        product["attribution"] + "\n\n" + "\n\n".join(notices[key] for key in sorted(notices)) + "\n",
        encoding="utf-8",
    )


BUILDERS = {"cargo": cargo_build}


def bundle(slug, product, scratch):
    source, output = scratch / "src", scratch / "bundle"
    output.mkdir()
    checkout(source, product["repository"], product["revision"])
    for dependency in product.get("checkouts", []):
        checkout(inside(source, dependency["path"]), dependency["repository"], dependency["revision"])
    shutil.copyfile(inside(source, product["license"]), output / "LICENSE")
    BUILDERS[product["builder"]](source, output, product)
    return output


def registry_reference_missing(error):
    message = error.lower()
    if any(marker in message for marker in ("not found", "manifest_unknown", "name_unknown")):
        return True
    # GHCR can deny the pull-token request before the first push creates a
    # package. A subsequent push still requires package write access.
    return "ghcr.io/token?" in message and "403 forbidden" in message


def publish(args, product, output):
    package = f"ghcr.io/{args.owner}/{args.product}-dist"
    revision = product["revision"]
    reference = f"{package}:sha-{revision}"
    channel = f"channel-{args.channel}"
    checkouts = json.dumps(product.get("checkouts", []), sort_keys=True, separators=(",", ":"))
    env = {**os.environ, "DOCKER_CONFIG": str(output.parent / "registry-config")}
    token = env.pop("PACKAGES_TOKEN", "")
    if not token:
        raise ValueError("PACKAGES_TOKEN is missing")
    subprocess.run(
        ["oras", "login", "ghcr.io", "--username", args.actor, "--password-stdin"],
        input=token + "\n", text=True, env=env, check=True,
    )
    found = subprocess.run(
        ["oras", "resolve", reference], env=env, check=False, capture_output=True, text=True,
    )
    digest = found.stdout.strip()
    if found.returncode == 0:
        if not DIGEST.fullmatch(digest):
            raise ValueError("registry returned an invalid digest")
        existing = json.loads(run("oras", "manifest", "fetch", f"{package}@{digest}", env=env, capture=True))
        annotations = existing.get("annotations", {})
        if annotations.get(REVISION) != revision or annotations.get(DEPENDENCIES) != checkouts:
            raise ValueError("revision tag is occupied by a different source or dependency set")
        expected = {item.name for item in output.iterdir()}
        actual = {layer.get("annotations", {}).get("org.opencontainers.image.title")
                  for layer in existing.get("layers", [])}
        if actual != expected:
            raise ValueError("revision tag is occupied by a different set of assets")
    elif registry_reference_missing(found.stderr):
        run(
            "oras", "push", reference,
            "--annotation", f"{REVISION}={revision}",
            "--annotation", f"{SOURCE}=https://github.com/{args.repository}",
            "--annotation", f"{DEPENDENCIES}={checkouts}",
            "--annotation", f"org.opencontainers.image.description={product['attribution']}",
            *(f"{item.name}:application/octet-stream" for item in sorted(output.iterdir())),
            cwd=output, env=env,
        )
        digest = run("oras", "resolve", reference, env=env, capture=True).strip()
        if not DIGEST.fullmatch(digest):
            raise ValueError("published manifest did not resolve by digest")
    else:
        raise ValueError("the registry could not confirm whether the revision already exists")
    run("oras", "tag", f"{package}@{digest}", channel, env=env)
    print(f"{package}@{digest} ({channel})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "matrix", "build", "publish"))
    parser.add_argument("--product")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--owner", choices=("xehhq", "bitzzzdev"))
    parser.add_argument("--channel", choices=("dev", "pre-prod", "prod"))
    parser.add_argument("--actor")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    args = parser.parse_args()
    try:
        with (ROOT / "products.toml").open("rb") as file:
            products = tomllib.load(file)["products"]
        for slug, product in products.items():
            validate_product(slug, product)
        if args.command == "check":
            return 0
        if args.command == "matrix":
            print(json.dumps(sorted(products)))
            return 0
        if args.product not in products:
            parser.error("select a product from products.toml")
        if args.command == "build" and args.output is None:
            parser.error("build requires --output")
        if args.command == "publish":
            if not all((args.owner, args.channel, args.actor, args.repository)):
                parser.error("publish requires --owner, --channel, --actor and the catalog --repository")
            if not REPOSITORY.fullmatch(args.repository) or args.repository.split("/")[0].lower() != args.owner:
                parser.error("catalog repository must belong to the publishing owner")
        product = products[args.product]
        if args.command == "build":
            with tempfile.TemporaryDirectory() as temp:
                output = bundle(args.product, product, Path(temp))
                shutil.copytree(output, args.output)
        else:
            if args.output is None or not args.output.is_dir():
                parser.error("publish requires the directory produced by build")
            names = {item["asset"] for item in product["binaries"]}
            if {item.name for item in args.output.iterdir()} != names | {"LICENSE", "THIRD-PARTY-NOTICES.txt"}:
                raise ValueError("bundle files do not match the catalog")
            with tempfile.TemporaryDirectory() as temp:
                staged = Path(temp) / "bundle"
                shutil.copytree(args.output, staged)
                publish(args, product, staged)
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"release publication failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
