#!/usr/bin/env bash
# Retries creating the Always Free Arm VM until Oracle has capacity ("Out of capacity" errors).
# Run it in Oracle Cloud Shell (console top bar: the >_ icon), where the oci CLI is already signed in:
#
#   git clone https://github.com/Al0kMishra/practice-desk.git && cd practice-desk
#   bash deploy/oracle/launch-retry.sh "ssh-ed25519 AAAA... practice-desk"
#
# Optional environment overrides: OCPUS (default 1), MEMORY_GB (default 6), INTERVAL_S (default 180),
# NAME (default practice-desk).
# It only ever creates ONE instance, stops as soon as that succeeds, and stops on any error other than
# capacity / rate limiting, so it cannot run up resources. Within the free tier: A1.Flex up to the Always
# Free quota, public subnet, default boot volume.
set -uo pipefail

SSH_KEY="${1:-}"
[[ "$SSH_KEY" == ssh-* ]] || { echo "usage: bash $0 \"ssh-ed25519 AAAA... practice-desk\"" >&2; exit 2; }
OCPUS="${OCPUS:-1}"; MEMORY_GB="${MEMORY_GB:-6}"; INTERVAL_S="${INTERVAL_S:-180}"; NAME="${NAME:-practice-desk}"
SHAPE=VM.Standard.A1.Flex
TENANCY="${OCI_TENANCY:-$(oci iam compartment list --all --query 'data[0]."compartment-id"' --raw-output 2>/dev/null)}"
[ -n "$TENANCY" ] || { echo "could not determine the tenancy OCID; are you in Oracle Cloud Shell?" >&2; exit 1; }
C="$TENANCY"   # root compartment

# Stop if an instance with this name already exists (e.g. a previous run succeeded).
existing=$(oci compute instance list -c "$C" --display-name "$NAME" --query 'data[?"lifecycle-state"!=`TERMINATED`].id | [0]' --raw-output 2>/dev/null)
if [ -n "$existing" ] && [ "$existing" != "null" ]; then echo "An instance named '$NAME' already exists: $existing"; exit 0; fi

AD=$(oci iam availability-domain list -c "$C" --query 'data[0].name' --raw-output)
IMAGE=$(oci compute image list -c "$C" --operating-system "Canonical Ubuntu" --operating-system-version "24.04" \
        --shape "$SHAPE" --sort-by TIMECREATED --sort-order DESC \
        --query 'data[?!contains("display-name", `Minimal`)] | [0].id' --raw-output)

# Public subnet: reuse one if it exists, otherwise create a VCN + internet gateway + route + public subnet.
SUBNET=$(oci network subnet list -c "$C" --query 'data[?"prohibit-public-ip-on-vnic"==`false`] | [0].id' --raw-output 2>/dev/null)
if [ -z "$SUBNET" ] || [ "$SUBNET" = "null" ]; then
  echo "No public subnet found: creating practice-desk-vcn"
  VCN=$(oci network vcn create -c "$C" --display-name practice-desk-vcn --cidr-blocks '["10.0.0.0/16"]' \
        --dns-label pdvcn --wait-for-state AVAILABLE --query 'data.id' --raw-output) || exit 1
  IGW=$(oci network internet-gateway create -c "$C" --vcn-id "$VCN" --is-enabled true --display-name practice-desk-igw \
        --wait-for-state AVAILABLE --query 'data.id' --raw-output) || exit 1
  RT=$(oci network vcn get --vcn-id "$VCN" --query 'data."default-route-table-id"' --raw-output)
  oci network route-table update --rt-id "$RT" --force \
      --route-rules "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$IGW\"}]" >/dev/null || exit 1
  SUBNET=$(oci network subnet create -c "$C" --vcn-id "$VCN" --cidr-block 10.0.0.0/24 --display-name practice-desk-public \
           --dns-label pdpub --prohibit-public-ip-on-vnic false --wait-for-state AVAILABLE --query 'data.id' --raw-output) || exit 1
fi

echo "AD:     $AD"
echo "Image:  $IMAGE"
echo "Subnet: $SUBNET"
echo "Shape:  $SHAPE, $OCPUS OCPU, $MEMORY_GB GB; retrying every ${INTERVAL_S}s (Ctrl-C to stop)"
[ -n "$IMAGE" ] && [ "$IMAGE" != "null" ] || { echo "no Ubuntu 24.04 image found for $SHAPE" >&2; exit 1; }

KEYFILE=$(mktemp); printf '%s\n' "$SSH_KEY" > "$KEYFILE"; trap 'rm -f "$KEYFILE"' EXIT
attempt=0
while true; do
  attempt=$((attempt + 1))
  out=$(oci compute instance launch -c "$C" --availability-domain "$AD" --display-name "$NAME" \
        --shape "$SHAPE" --shape-config "{\"ocpus\":$OCPUS,\"memoryInGBs\":$MEMORY_GB}" \
        --image-id "$IMAGE" --subnet-id "$SUBNET" --assign-public-ip true \
        --ssh-authorized-keys-file "$KEYFILE" --wait-for-state RUNNING 2>&1)
  if [ $? -eq 0 ]; then
    ID=$(printf '%s' "$out" | python3 -c 'import sys,json; print(json.load(sys.stdin)["data"]["id"])' 2>/dev/null)
    IP=$(oci compute instance list-vnics --instance-id "$ID" --query 'data[0]."public-ip"' --raw-output 2>/dev/null)
    echo "$(date '+%F %T') attempt $attempt: CREATED. Public IP: ${IP:-see the console}"
    exit 0
  fi
  if printf '%s' "$out" | grep -qiE 'out of (host )?capacity|TooManyRequests|InternalError'; then
    echo "$(date '+%F %T') attempt $attempt: no capacity yet; next try in ${INTERVAL_S}s"
    sleep "$INTERVAL_S"
  else
    echo "$(date '+%F %T') attempt $attempt: stopped on an unexpected error:" >&2
    printf '%s\n' "$out" | tail -20 >&2
    exit 1
  fi
done
