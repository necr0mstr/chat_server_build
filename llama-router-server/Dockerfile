# Stage 1: Compile llama.cpp specifically for Ada Lovelace (sm_89)
FROM nvidia/cuda:12.6.3-devel-ubuntu24.04 AS text-build

RUN apt-get update && apt-get install -y --no-install-recommends \
    git cmake build-essential ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
ARG REPO_HOST=github.com
ARG REPO_PATH=ggml-org/llama.cpp.git
RUN git clone --depth 1 "https://${REPO_HOST}/${REPO_PATH}" source


RUN cmake -S source -B out \
    -DCMAKE_BUILD_TYPE=Release \
    -DGGML_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES=89 \
    -DBUILD_SHARED_LIBS=OFF \
    -DLLAMA_CURL=OFF \
    -DLLAMA_BUILD_TESTS=OFF \
    -DLLAMA_BUILD_EXAMPLES=OFF && \
    cmake --build out --target llama-server --parallel $(nproc)

# Stage 2: Clean runtime image matching your original setup
FROM nvidia/cuda:12.6.3-runtime-ubuntu24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=text-build /build/out/bin/llama-server /usr/local/bin/llama-server
RUN chmod +x /usr/local/bin/llama-server

ENTRYPOINT ["llama-server"]
