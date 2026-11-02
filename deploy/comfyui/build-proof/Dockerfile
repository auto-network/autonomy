# MOSS-Image proof image: ComfyUI v0.42.1 on the official PyTorch 2.14.1 / CUDA 13.0 runtime.
FROM pytorch/pytorch@sha256:3c0b174a1339193a5bcc4b37d737c9f5ca3c4782a2293d3888e4271367eddf44

# ComfyUI source: codeload tarball of commit 63be2f9b82ad0dac88a7ceaa28a9cf3154125a18 (tag v0.42.1).
COPY ComfyUI-v0.42.1.tar.gz /tmp/comfyui.tar.gz
RUN echo "0c0100cb1cb1b3dd07122bf882bd89bee08aa5d3ed3de1e8bfda243e98ad23dd  /tmp/comfyui.tar.gz" | sha256sum -c - \
 && mkdir /opt/ComfyUI && tar -xzf /tmp/comfyui.tar.gz -C /opt/ComfyUI --strip-components=1 && rm /tmp/comfyui.tar.gz

# Dependencies: binary wheels only, every one hash-locked, fetched from PyPI; nothing resolved at build time.
COPY requirements.lock /tmp/requirements.lock
RUN pip install --break-system-packages --no-cache-dir --no-deps --only-binary :all: --require-hashes -r /tmp/requirements.lock \
 && rm /tmp/requirements.lock \
 && pip check

# Security overlay: fixed releases of base-image packages that grype flagged Critical/High. uv is unused and removed.
COPY security-overlay.lock /tmp/security-overlay.lock
RUN pip install --break-system-packages --no-cache-dir --no-deps --only-binary :all: --require-hashes -r /tmp/security-overlay.lock \
 && pip uninstall --break-system-packages -y uv \
 && rm /tmp/security-overlay.lock \
 && test ! -e /usr/local/bin/uv && test ! -e /usr/local/bin/uvx \
 && pip check \
 && pip list --format=freeze > /opt/pip-freeze.txt

# The base image already has uid 1000 (ubuntu); assert that, rename it, and fail the build if the base ever changes it.
RUN test "$(getent passwd 1000 | cut -d: -f1,3,4,6)" = "ubuntu:1000:1000:/home/ubuntu" \
 && test "$(getent group 1000 | cut -d: -f1)" = "ubuntu" \
 && groupmod -n autonomy ubuntu \
 && usermod -l autonomy -d /home/autonomy -m ubuntu \
 && test "$(getent passwd autonomy | cut -d: -f3,4,6)" = "1000:1000:/home/autonomy"
USER 1000:1000
WORKDIR /opt/ComfyUI
HEALTHCHECK CMD python3 -c "import torch; torch.zeros(1, device='cuda')"
ENTRYPOINT ["python3", "main.py"]
