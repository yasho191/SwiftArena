# AWS Emulator, AWS's local emulator of its APIs, pinned and verified, for the tests marked
# `emulator`. The package is checked three ways before it is installed: AWS's signature, the
# fingerprint of the key that made it, and the digest of this exact version.
FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal

ARG EMULATOR_VERSION=1.0.1302
ARG EMULATOR_SHA256=6d2a4b97b287fc9543e9cd7f16838efaa8651aeb6e8e58435b22b8070be7edbe
# The key AWS signs the packages with, as its install guide publishes it.
ARG SIGNING_KEY_FINGERPRINT=98BCF336A3BE53B734E967C52E5BF49BD940F624
ARG PACKAGES=https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS

RUN set -eu; \
    file="aws-emulator-${EMULATOR_VERSION}-1-x86_64.rpm"; \
    cd /tmp; \
    curl -fsSLO "${PACKAGES}/${file}"; \
    curl -fsSLO "${PACKAGES}/${file}.sig"; \
    curl -fsSLo signing.asc https://downloads.aws.com/keys/gpg/current.asc; \
    echo "${EMULATOR_SHA256}  ${file}" | sha256sum -c -; \
    export GNUPGHOME="$(mktemp -d)"; \
    gpg --batch --no-autostart --with-colons --show-keys signing.asc \
        | awk -F: '/^fpr/ {print $10; exit}' | grep -qx "${SIGNING_KEY_FINGERPRINT}"; \
    gpg --batch --dearmor < signing.asc > signing.gpg; \
    gpg --batch --no-autostart --no-default-keyring --keyring ./signing.gpg \
        --verify "${file}.sig" "${file}"; \
    rpm -i "${file}"; \
    rm -rf "${GNUPGHOME}" "${file}" "${file}.sig" signing.asc signing.gpg; \
    mkdir -p /home/emulator; \
    chown 1000 /home/emulator

USER 1000
ENV HOME=/home/emulator EMULATOR_BIND_ADDRESS=0.0.0.0
ENTRYPOINT ["aws-emulator", "--telemetry", "off"]
