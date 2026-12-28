# Licensing and third-party notices

Copyright (c) 2026 Black-pixcel

The [MIT License](../LICENSE) covers the original project code, tests, documentation, synthetic fixtures and original demo material to the extent the author holds rights in them. Keep the copyright and permission notice with copies or substantial portions of the software. AI tools assisted development as described in the [README](../README.md).

## What the checkout contains

The screenshots and silent walkthrough show this application with fictional feeds, companies and candidate details. The checkout includes no external job listings, candidate documents, model weights, font files, vendored packages or third-party source archives. The interface uses system fonts. PDF and DOCX output refers to fonts by name.

## Separately obtained software

Third-party software and any third-party content retain their respective licenses. The project license grants no rights to third-party brands, services or data.

- [Core and test dependencies](../requirements.txt) include FastAPI, Pydantic, pytest and python-docx under MIT, Starlette, Uvicorn and ReportLab under BSD terms, Pillow under MIT-CMU, certifi under MPL-2.0 and opentelemetry-api under Apache-2.0. These are examples from the pinned distributions.
- [Browser tools](../requirements-browser.txt) and the Chromium binary are installed separately. [Optional clients](../requirements-live.txt) are outside the offline demo. Review provider terms before using a live integration.
- The [Dockerfile](../Dockerfile) and [Compose configuration](../compose.yaml) reference Python and HAProxy images. Pulling or building images brings in additional packages with their own terms.

Before redistributing a built image, environment or browser bundle, check the licenses and notices supplied with those exact artifacts, including transitive dependencies and bundled libraries.
