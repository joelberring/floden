# Radiance (LBNL) byggd från taggad källkod, för tools/validera_radiance.py.
# Bygg:  docker build -t floden-radiance:lbnl tools/radiance
# Kör:   tools/validera_radiance.py ... --docker-image floden-radiance:lbnl
ARG RADIANCE_TAGG=rad6R0P3
FROM ubuntu:24.04 AS bygg
ARG RADIANCE_TAGG
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      build-essential cmake git ca-certificates csh tcsh libx11-dev libgl-dev libglu1-mesa-dev && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "${RADIANCE_TAGG}" https://github.com/LBNL-ETA/Radiance.git /src \
    && git -C /src rev-parse HEAD > /RADIANCE_COMMIT && echo "${RADIANCE_TAGG}" > /RADIANCE_TAGG
# CMake-filerna har x86-flaggor (-mavx2/-mfma) hårdkodade; ta bort dem på arm64.
RUN if [ "$(uname -m)" != "x86_64" ]; then \
      grep -rlE -- '-mavx2|-mfma' /src --include=CMakeLists.txt --include='*.cmake' \
      | xargs -r sed -i -e 's/-mavx2//g' -e 's/-mfma//g'; fi
RUN mkdir /b && cd /b \
    && cmake /src -DCMAKE_BUILD_TYPE=Release -DBUILD_HEADLESS=ON -DCMAKE_INSTALL_PREFIX=/opt/radiance \
    && make -j8 && make install
FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libx11-6 libgl1 libglu1-mesa csh && rm -rf /var/lib/apt/lists/*
COPY --from=bygg /opt/radiance /opt/radiance
COPY --from=bygg /RADIANCE_COMMIT /RADIANCE_TAGG /
ENV PATH=/opt/radiance/bin:$PATH RAYPATH=.:/opt/radiance/lib
