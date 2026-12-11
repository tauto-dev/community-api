# Every image this repo builds, in one place: Dockerfiles, build args, tags.
# Run from the repo root (the build context):
#   docker buildx bake -f docker/docker-bake.hcl              # all images
#   docker buildx bake -f docker/docker-bake.hcl ansible-13   # one image
#   docker buildx bake -f docker/docker-bake.hcl tenant       # one API
#   docker buildx bake -f docker/docker-bake.hcl --print      # show the plan
# CI builds them on change, publishes them from main and develop (with REGISTRY,
# BRANCH and SHA set) and on each release (with VERSION set too).

variable "REGISTRY" {
  default = "ghcr.io/tauto-dev"
}

# Branch the images are published from: the moving tag, and the prefix of the
# immutable <BRANCH>-sha-<SHA> one.
variable "BRANCH" {
  default = "main"
}

# Short commit sha; when set, every image also gets an immutable <tag>-sha-<SHA>.
variable "SHA" {
  default = ""
}

# Release version (set on a release), e.g. 1.4.0: the API images
# are also tagged with it and report it as APP_VERSION (GlitchTip, OTel).
variable "VERSION" {
  default = ""
}

# "gha" in CI: per-image GitHub Actions layer cache. Empty locally.
variable "CACHE" {
  default = ""
}

# The Ansible releases offered to playbooks (ANSIBLE_IMAGES in the tenant API).
variable "ANSIBLE_VERSIONS" {
  default = ["12.3.0", "13.8.0", "14.2.0"]
}

function "tags" {
  params = [image, tag]
  result = SHA == "" ? ["${REGISTRY}/${image}:${tag}"] : ["${REGISTRY}/${image}:${tag}", "${REGISTRY}/${image}:${tag}-sha-${SHA}"]
}

function "cache_from" {
  params = [scope]
  result = CACHE == "gha" ? ["type=gha,scope=${scope}"] : []
}

function "cache_to" {
  params = [scope]
  result = CACHE == "gha" ? ["type=gha,mode=max,scope=${scope}"] : []
}

# SBOM + max-mode SLSA provenance on published images (SHA set by images.yml).
# Off for local builds: the default docker driver cannot store attestations.
function "attest" {
  params = []
  result = SHA == "" ? [] : ["type=sbom", "type=provenance,mode=max"]
}

group "default" {
  targets = ["api", "ansible", "ansible-cloud"]
}

# One image per API (community-api-root, community-api-tenant), each from its
# own docker/api-<app>.Dockerfile.
target "api" {
  name       = app
  matrix     = { app = ["root", "tenant"] }
  context    = "."
  dockerfile = "docker/api-${app}.Dockerfile"
  args = {
    APP_VERSION = VERSION != "" ? VERSION : (SHA != "" ? "${BRANCH}-${SHA}" : "dev")
  }
  tags       = concat(tags("community-api-${app}", BRANCH), VERSION != "" ? ["${REGISTRY}/community-api-${app}:${VERSION}"] : [])
  attest     = attest()
  cache-from = cache_from("api-${app}")
  cache-to   = cache_to("api-${app}")
}

# One runner image per Ansible release, tagged with its major version.
target "ansible" {
  name       = "ansible-${split(".", version)[0]}"
  matrix     = { version = ANSIBLE_VERSIONS }
  context    = "."
  dockerfile = "docker/ansible-runner.Dockerfile"
  target     = "play"
  args       = { ANSIBLE_VERSION = version }
  # main keeps the bare major the tenant API runs (ANSIBLE_IMAGES); other
  # branches get <major>-<branch>, so a develop build never replaces it.
  tags       = tags("community-ansible", BRANCH == "main" ? split(".", version)[0] : "${split(".", version)[0]}-${BRANCH}")
  attest     = attest()
  cache-from = cache_from("ansible-${split(".", version)[0]}")
  cache-to   = cache_to("ansible-${split(".", version)[0]}")
}

# The runner plus the cloud SDKs (about 1.5 GB more, mostly azure), for
# inventory syncs only (ANSIBLE_CLOUD_IMAGE). One image, on the newest Ansible:
# a sync only runs ansible-inventory.
target "ansible-cloud" {
  context    = "."
  dockerfile = "docker/ansible-runner.Dockerfile"
  target     = "cloud"
  args       = { ANSIBLE_VERSION = ANSIBLE_VERSIONS[length(ANSIBLE_VERSIONS) - 1] }
  tags       = tags("community-ansible-cloud", BRANCH)
  attest     = attest()
  cache-from = cache_from("ansible-cloud")
  cache-to   = cache_to("ansible-cloud")
}

