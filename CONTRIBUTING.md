# Contributing

Use the `dev` branch for catalog changes. Each product entry pins a full source commit and lists the build outputs. Source changes belong in the product repository first.

Run `python3 publish.py check` and `python3 -m unittest discover -s tests -v` before submitting a change. The publisher builds only after a push to a release branch. Promotion to `prod` requires human verification of `pre-prod`.

Report release security issues through the contact path in [SECURITY.md](SECURITY.md).
