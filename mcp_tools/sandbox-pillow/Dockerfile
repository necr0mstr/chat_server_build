# Sandbox image with common libraries pre-installed (the sandbox has no network at runtime).

# Build command:  docker build -t sandbox-python:libs .

# Then set SANDBOX_PYTHON_IMAGE=sandbox-python:libs on the sandbox-runner service.

# Add or remove packages to match what your projects import.
FROM python:3.12-slim
RUN pip install --no-cache-dir pillow pytest numpy
