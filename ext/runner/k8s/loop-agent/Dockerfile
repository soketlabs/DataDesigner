# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Loop-agent OCI image: the LLM-driven `loop` agent that drives --agent loop episodes
# (defend patch/audit; and, under containment + authorization, offensive red-team).
#
# Minimal by design: ubuntu:22.04 already ships glibc/libgcc/libm (the only shared libs the
# loop ELF needs), so we just add the binary. Python 3.10 + gcc for defend-task build/run come
# from host /usr mounts at runtime (nodes are ubuntu 22.04), keeping the image small and the
# build network-free (no apt). The repo + loop deps are mounted at runtime, not baked.
FROM ubuntu:22.04
COPY loop /usr/local/bin/loop
RUN chmod 0755 /usr/local/bin/loop
ENV LOOP_BIN=/usr/local/bin/loop \
    DATAGEN_SANDBOXED=1 \
    PYTHONDONTWRITEBYTECODE=1
# Entrypoint is the datagen runner; args select the registry/env/scale at launch.
ENTRYPOINT ["/usr/bin/python3","-u","-m","ext.runner.run"]
