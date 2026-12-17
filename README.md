# devTag

A GitHub catalog and binary distribution for XEH products. GitHub runs the publisher, and GitLab mirrors the catalog source. Git tracks the catalog, build instructions and pinned source commits. GitHub Container Registry stores the binaries, licenses and their SHA-256 digests. Downloads use the OCI Distribution API over HTTPS and require no GitHub account when packages are public.

| Product | Registry package | Contents |
| --- | --- | --- |
| QuickShelf | `quickshelf-dist` | `quick-shelf-x86_64-unknown-linux-gnu` |
| DEVdots | `devdots-dist` | `devdots-config-screen-x86_64-unknown-linux-gnu`, `devdots-image-shelf-x86_64-unknown-linux-gnu` |

Each package also contains `LICENSE` and `THIRD-PARTY-NOTICES.txt`. The initial target is Linux x86-64 with glibc.

## Install a product

From a copy of this catalog, run Python 3.11 or newer:

```sh
python3 releases.py list --product devdots --channel pre-prod
python3 releases.py fetch --product devdots --channel pre-prod \
  --asset devdots-image-shelf-x86_64-unknown-linux-gnu --output ./image-shelf
chmod +x ./image-shelf
./image-shelf --help
```

Pass multiple `--asset` arguments with `--directory` to resolve and verify several files from one manifest. Use `--revision` with a full source commit or `--digest` with the manifest digest for a pinned download. The client verifies the returned file against its manifest and replaces the destination only after the check passes. It tries the XEHhq namespace first and the bitzzzdev namespace when the primary endpoint is unavailable. Content verification failures stop the download. No GitHub Releases or Actions artifacts are required.

## Publish a product

Register the source repository, full revision, build inputs and output file names in `products.toml`. The Cargo builder accepts multiple binaries and pinned dependency checkouts. Other build systems can be added to `BUILDERS` in `publish.py`. Each product receives a separate OCI package. The `dev`, `pre-prod` and `prod` branches select the matching channel tag.

Each publishing job tests and builds the source on its own runner, then pushes the resulting files. The built-in Actions token receives package write access for that job. The personal catalog runs the same process with its own token and registry namespace.

GitHub initially makes new Container Registry packages private. In each publishing account's package settings, change the package visibility to Public and verify a download without credentials. The package should be linked to the corresponding catalog repository so its workflow can publish subsequent builds. Public visibility on GHCR cannot be made private again. [GitHub package settings](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

A revision tag is reused only if its recorded dependency set and asset names match the catalog. If a rebuild changes a dependency, record that change in the product repository and publish a new source revision. For a channel rollback, retag a previously verified revision to the channel using `oras tag`. Its revision tag and digest remain the same.

## Hosting and license

GitHub currently documents free Container Registry storage and bandwidth. Platform limits and pricing remain subject to GitHub's terms. [Container Registry limits](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) · [GitHub Packages billing](https://docs.github.com/en/billing/managing-billing-for-your-products/managing-billing-for-github-packages/about-billing-for-github-packages)

The platform uses the [Dev Personal Public License 1.0](https://bitz.is-a.dev/licensepublic). The product and dependency licenses shipped in each package continue to apply. QuickShelf was originally developed by Dev Borah (bitzzdev). [QuickShelf origin](https://github.com/bitzzdev/quickShelf)

Originally developed by Dev Borah (bitzzdev). [Official website](https://bitz.is-a.dev/)
