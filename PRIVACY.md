# Download privacy

The download client asks GitHub Container Registry for an anonymous package-read token and sends requests for the selected product, revision and files. GitHub receives the connection details and handles request data under its own privacy statement. [GitHub General Privacy Statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement)

The client keeps the read token in memory for the download. It writes verified files to the requested local path and removes its temporary files. This catalog runs no download tracking or analytics service.

Product software may have its own behavior once installed. Its source repository and license are listed in the catalog and package.
