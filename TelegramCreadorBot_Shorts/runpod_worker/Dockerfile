FROM nvidia/cuda:12.8.1-cudnn-devel-ubuntu24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    HF_HUB_ENABLE_HF_TRANSFER=1 \
    HF_HOME=/runpod-volume/huggingface

RUN apt-get update && apt-get install -y --no-install-recommends \
      git curl ca-certificates ffmpeg python3 python3-venv python3-pip \
    && rm -rf /var/lib/apt/lists/*

RUN pip3 install --break-system-packages --no-cache-dir uv
RUN git clone --depth 1 https://github.com/Lightricks/LTX-2.git /opt/LTX-2
WORKDIR /opt/LTX-2
RUN uv sync --extra natten
RUN uv pip install --python .venv/bin/python runpod huggingface_hub hf-transfer
COPY handler.py /opt/LTX-2/handler.py

CMD ["uv", "run", "python", "-u", "handler.py"]
