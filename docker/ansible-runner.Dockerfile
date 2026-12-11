# Ansible runner image, the container Kubernetes Jobs run playbooks in. One
# Dockerfile for every supported Ansible: the version is a build arg, and the
# versions built and published are listed once, in docker/docker-bake.hcl.
# apk pins are fuzzy (~=) on purpose: Alpine rotates exact package revisions
# out of its repos, so exact pins break rebuilds within weeks.
#
# Not distroless: Ansible's local connection and its command/shell/raw/script
# modules exec /bin/sh, and runs need ssh, sshpass, git, rsync and nc. What a
# playbook gets is as close as that allows: no package manager, no pip, no
# sudo/su, no setuid binary, a numeric non-root user. With the pod's
# allowPrivilegeEscalation=false and dropped capabilities (tenant/models/
# k8s_jobs.py), `become` on localhost has no way to root.
#
# Two images from this file (targets in docker/docker-bake.hcl):
# - play (default, bake target `ansible`, tagged <major>): what every playbook run uses.
# - cloud (bake target `ansible-cloud`): play plus the cloud SDKs the inventory
#   plugins of inventory sources need, used only by sync runs
#   (tenant/services/inventory_sync.py, ANSIBLE_CLOUD_IMAGE).
#
# Size: the `ansible` package is ~95 vendor collections; their precompiled
# bytecode (~210 MB), docs and changelogs are dropped. A run imports only the
# few plugins it uses, which Python compiles in memory (the venv is read-only).
FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f AS build

# Ansible 12 = ansible-core 2.19, 13 = 2.20, 14 = 2.21.
ARG ANSIBLE_VERSION=12.3.0

# Plus the controller-side libraries of the most used filters and modules:
# jsonschema (ansible.utils.validate), netaddr (ansible.utils.ipaddr & co),
# jmespath (community.general.json_query). They run in the pod, not on the
# target, so a playbook can't install them itself.
RUN apk add --no-cache python3~=3.12 \
    && python3 -m venv /opt/ansible-venv \
    && /opt/ansible-venv/bin/pip install --no-cache-dir "ansible==${ANSIBLE_VERSION}" \
        jsonschema netaddr jmespath \
    && C=/opt/ansible-venv/lib/python3.12/site-packages/ansible_collections \
    && find "$C" -type d -name __pycache__ -prune -exec rm -rf {} + \
    && find "$C" -type d \( -name docs -o -name changelogs -o -name tests \) -prune -exec rm -rf {} + \
    && find "$C" -type f \( -name '*.md' -o -name '*.rst' \) -delete

# pip goes: a playbook can't install anything at run time.
FROM build AS play-venv
RUN /opt/ansible-venv/bin/pip uninstall -y pip setuptools wheel

# The SDKs the inventory plugins import: amazon.aws.aws_ec2 (boto3),
# google.cloud.gcp_compute (google-auth, requests), community.vmware
# (pyvmomi), azure.azcollection.azure_rm (the collection's pinned list: its
# shared module imports ~46 management SDKs at once, so it can't be trimmed;
# minus azure-servicebus and azure-iot-hub, whose uamqp has no musl wheel and
# which only their own data-plane modules use). SDK bytecode is kept: every
# sync imports them.
# ponytail: SDKs unpinned beyond the azure list; pin them here if a release breaks a plugin.
FROM build AS cloud-venv
SHELL ["/bin/ash", "-o", "pipefail", "-c"]
RUN AZURE=/opt/ansible-venv/lib/python3.12/site-packages/ansible_collections/azure/azcollection \
    && REQS="$(find "$AZURE" -maxdepth 1 -name 'requirements*.txt' | sort | head -n 1)" \
    && grep -v -E '^azure-(servicebus|iot-hub)' "$REQS" > /tmp/azure.txt \
    && /opt/ansible-venv/bin/pip install --no-cache-dir boto3 botocore google-auth requests pyvmomi \
        -r /tmp/azure.txt \
    # The azure list pins azure-cli-core, which pins msal 1.33.0b1, which caps
    # cryptography <48: three HIGH advisories, fixed in 50. msal's cap is only
    # forward-caution (it signs JWTs and loads PEM keys), so lift it; pyOpenSSL
    # moves with cryptography.
    # ponytail: drop this once the azure collection's pins allow cryptography>=50.
    && /opt/ansible-venv/bin/pip install --no-cache-dir --no-deps 'cryptography>=50' 'pyopenssl>=26.4' \
    && /opt/ansible-venv/bin/pip uninstall -y pip setuptools wheel

FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f AS runtime

# Same python3 as the build stage: the venv links to it.
RUN apk add --no-cache \
    python3~=3.12 \
    git~=2.49 \
    openssh-client~=10.0 \
    sshpass~=1.10 \
    rsync~=3.5 \
    netcat-openbsd~=1.229 \
    && adduser -D -u 1000 ansible \
    && find / -xdev -perm /6000 -type f -exec chmod a-s {} + \
    && apk --purge del apk-tools \
    && rm -rf /etc/apk /lib/apk /var/cache/apk /usr/share/apk

# Tauto fact-capture callback plugin — enabled per run by the tenant API via
# ANSIBLE_CALLBACK_PLUGINS + ANSIBLE_CALLBACKS_ENABLED. Root-owned, read-only
# to the run user.
COPY tenant/ansible_plugins/callback/ /opt/ansible-plugins/callback/

# Numeric so Kubernetes can verify runAsNonRoot; matches runAsUser in k8s_jobs.py.
USER 1000:1000

# The venv is root-owned and the root filesystem read-only: nothing to write.
ENV PATH="/opt/ansible-venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /home/ansible

ENTRYPOINT []

CMD ["ansible", "--help"]

FROM runtime AS cloud
COPY --from=cloud-venv /opt/ansible-venv /opt/ansible-venv

# Last, so a plain `docker build` gives the play image.
FROM runtime AS play
COPY --from=play-venv /opt/ansible-venv /opt/ansible-venv
