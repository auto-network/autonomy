# MOSS-Image proof image: ComfyUI v0.43.0 on the official PyTorch 2.14.1 / CUDA 13.0 runtime.
FROM pytorch/pytorch@sha256:3c0b174a1339193a5bcc4b37d737c9f5ca3c4782a2293d3888e4271367eddf44

# ComfyUI source: codeload tarball of commit 426f5eea52a7ece1dd599fff4cb6cd1f352ddd24 (tag v0.43.0).
COPY ComfyUI-v0.43.0.tar.gz /tmp/comfyui.tar.gz
RUN echo "96c0680fa97ae0f6a0cb23ae8f24347e076eb535b9b3292efcb4a98d72d67ce1  /tmp/comfyui.tar.gz" | sha256sum -c - \
 && mkdir /opt/ComfyUI && tar -xzf /tmp/comfyui.tar.gz -C /opt/ComfyUI --strip-components=1 && rm /tmp/comfyui.tar.gz

# Dependencies: binary wheels only, every one hash-locked; nothing resolved at build time.
COPY requirements.lock /tmp/requirements.lock
COPY wheels-comfy /tmp/wheels-comfy
RUN pip install --break-system-packages --no-cache-dir --no-deps --only-binary :all: --require-hashes \
      --find-links /tmp/wheels-comfy -r /tmp/requirements.lock \
 && rm -rf /tmp/wheels-comfy /tmp/requirements.lock \
 && pip check

# Security overlay: fixed releases of base-image packages that grype v0.120.1 flagged Critical/High
# (pillow, certifi, filelock, dnspython). Hash-pinned, no dependency resolution. uv is unused by ComfyUI and is removed.
COPY security-overlay.lock /tmp/security-overlay.lock
RUN pip install --break-system-packages --no-cache-dir --no-deps --only-binary :all: --require-hashes -r /tmp/security-overlay.lock \
 && pip uninstall --break-system-packages -y uv \
 && rm /tmp/security-overlay.lock \
 && test ! -e /usr/local/bin/uv && test ! -e /usr/local/bin/uvx \
 && pip check \
 && pip list --format=freeze > /opt/pip-freeze.txt

RUN useradd -u 1000 -m comfy || true
USER 1000:1000
WORKDIR /opt/ComfyUI
HEALTHCHECK CMD python3 -c "import torch; torch.zeros(1, device='cuda')"
ENTRYPOINT ["python3", "main.py"]
