# SDRangel

![Version: 0.7.1](https://img.shields.io/badge/Version-0.7.1-informational?style=flat-square)
![Type: application](https://img.shields.io/badge/Type-application-informational?style=flat-square)
![AppVersion: 8.4.0](https://img.shields.io/badge/AppVersion-8.4.0-informational?style=flat-square)
![Platforms: linux/arm64](https://img.shields.io/badge/Platforms-linux%2Farm64-informational?style=flat-square)

Run [SDRangel](https://www.sdrangel.org) headless on Kubernetes. This chart deploys `sdrangelsrv`, the GUI-less SDRangel server. You can also enable the [SDRangelCli](https://github.com/f4exb/sdrangelcli) web UI, behind a password-protected gateway, and SDRangel's built-in **MCP server**, so an AI assistant such as Claude can tune and decode for you.

## TL;DR

```bash
helm repo add chrisfu https://chrisfu.github.io/charts
helm repo update

# Server + web UI + MCP server (all ClusterIP), pinned to the node with the SDR plugged in
helm install sdrangel chrisfu/sdrangel --namespace sdr --create-namespace \
  --set nodeSelector."sdr\.example\.com/attached"=limesdr
```

By default nothing is exposed outside the cluster: reach the web UI and MCP server with `kubectl port-forward` until you choose how to expose them. Only the web UI is meant to go behind an ingress (`web.ingress.enabled=true`).

Then follow the instructions `helm install` prints.

## Contents

- [Introduction](#introduction)
- [Prerequisites](#prerequisites)
- [Container images](#container-images)
- [Installing the chart](#installing-the-chart)
- [Deploying with Argo CD](#deploying-with-argo-cd)
- [Uninstalling the chart](#uninstalling-the-chart)
- [Preparing the node: udev rules for SDR hardware](#preparing-the-node-udev-rules-for-sdr-hardware)
- [Scheduling onto the node with the SDR](#scheduling-onto-the-node-with-the-sdr)
- [Example configurations](#example-configurations)
- [Security model](#security-model)
- [Connecting Claude Desktop to the MCP server](#connecting-claude-desktop-to-the-mcp-server)
- [Tuning and operations](#tuning-and-operations)
- [Troubleshooting](#troubleshooting)
- [Parameters](#parameters)
- [License](#license)

## Introduction

The chart has three parts. All three are on by default, and none is exposed outside the cluster until you choose to:

| Component | What it is | Default | Exposure |
| --- | --- | --- | --- |
| **sdrangelsrv** | The SDRangel server, with the SDR attached over USB. It is controlled through its REST API. | Always on | ClusterIP. Never put it on an ingress: it has no authentication. |
| **web** | The SDRangelCli Angular app, served by a small nginx gateway. The gateway adds HTTP basic authentication and proxies the REST API on the same origin. | `web.enabled=true` | ClusterIP. The one component meant for an ingress (`web.ingress.enabled`, default `false`). |
| **mcp** | SDRangel's built-in [MCP server](https://github.com/f4exb/sdrangel/blob/master/plugins/feature/mcpserver/readme.md), protected by a bearer token. A sidecar enables it and keeps it running. | `mcp.enabled=true` | ClusterIP. For LAN clients use a source-restricted LoadBalancer; keep it off the internet. |

```mermaid
flowchart LR
    subgraph LAN["Your LAN"]
        B["Browser"]
        C["Claude Desktop<br/>(mcp-remote / sdrangel-mcp-bridge)"]
    end
    subgraph K8s["Kubernetes"]
        I["Ingress or<br/>LoadBalancer"]
        subgraph web["web pod"]
            G["nginx gateway<br/>basic auth"]
        end
        subgraph srv["sdrangelsrv pod (pinned to the SDR's node)"]
            S["sdrangelsrv<br/>REST API :8091<br/>MCP :8092"]
            M["mcp-configurator<br/>sidecar"]
        end
    end
    USB[("USB SDR<br/>LimeSDR, RTL-SDR...")]
    B -- "HTTPS + password" --> I --> G
    G -- "/ static UI<br/>/sdrangel API" --> S
    C -- "HTTP + bearer token<br/>LAN source ranges only" --> S
    M -- "adds and starts the MCP Server feature" --> S
    S --- USB
```

How the chart handles some upstream quirks:

- **Runs `sdrangelsrv` directly.** The image's own `/start.sh` only works with an interactive TTY and mis-passes the API port. The chart runs the server binary directly with explicit arguments.
- **Starts the MCP server headless.** `sdrangelsrv` has no flag for it: MCP is a "feature" plugin that must be added through the REST API, and it is not restored after a restart. The `mcp-configurator` sidecar adds it, applies the address, port and token, starts it, and checks again every 30 seconds. Recovery after restarts and token rotation are automatic.
- **Makes SDRangelCli work behind an ingress.** Upstream SDRangelCli hard-codes the API address as `http://<page hostname>:8091`. That fails behind an ingress, and mixed-content rules block it under HTTPS. The gateway serves the API at `/sdrangel` on the same origin, and an init container points the UI at it.
- **Keeps your settings.** SDRangel saves its settings on a clean shutdown. The chart gives it a persistent volume and a termination grace period so it can.

## Prerequisites

- Kubernetes 1.23+ and Helm 3.8+.
- **An `arm64` node.** The images are published for `linux/arm64` only, which suits a Raspberry Pi, a Turing Pi RK1 or an Orange Pi. On `amd64`, build the images from [sdrangel-docker](https://github.com/f4exb/sdrangel-docker), then set `image.repository`, `image.tag`, `web.image.repository` and `web.image.tag`. See [Container images](#container-images).
- A USB SDR plugged into one node, with [udev rules](#preparing-the-node-udev-rules-for-sdr-hardware) installed on that node.
- A storage class for the settings volume. The k3s `local-path` class works well.
- Optional: an ingress controller (ingress-nginx, Traefik, ...) or a load balancer implementation (MetalLB, k3s ServiceLB, ...).

## Container images

The chart runs `ghcr.io/chrisfu/sdrangelsrv` by default, tagged `v` + the chart's `appVersion`. These images are built by [chrisfu/sdrangelsrv-docker](https://github.com/chrisfu/sdrangelsrv-docker) for every SDRangel release, from SDRangel's own [sdrangel-docker](https://github.com/f4exb/sdrangel-docker) recipe, and tested before they are published. They are a drop-in replacement for the upstream `f4exb06/sdrangelsrv`:

- the same user (`sdr`, 1000:1000, in `plugdev`), paths, entrypoint and plugins, and 16-bit samples;
- a 340 MB download (905 MB on disk), instead of 1.6 GB (4.1 GB);
- the DSD demodulator (DMR, D-STAR, P25, YSF, NXDN) decodes voice without an AMBE dongle, and Angel61 V1 voice works. Both codecs are installed in the upstream image but not built in;
- published on GitHub Container Registry, which has no anonymous pull rate limit like Docker Hub's. The same images are on Docker Hub as `chrisfu/sdrangelsrv`.

New chart versions follow these images: within an hour of a new release image being published, a workflow in this repository opens a PR bumping `appVersion`. The PR installs the chart into a kind cluster on an arm64 runner and runs its helm test, and merges itself if that passes, which publishes the new chart version. A new SDRangel major version waits for a manual merge.

To use the upstream image instead (the latest is 8.2.0):

```yaml
image:
  repository: f4exb06/sdrangelsrv
  tag: v8.2.0
```

The web UI's `sdrangelcli` image still comes from `f4exb06/sdrangelcli`.

## Installing the chart

```bash
helm repo add chrisfu https://chrisfu.github.io/charts
helm repo update
helm install sdrangel chrisfu/sdrangel --namespace sdr --create-namespace -f my-values.yaml
```

`helm install` prints how to reach each enabled component, and how to read the generated password and token. To check the deployment:

```bash
helm test sdrangel --namespace sdr --logs
```

## Deploying with Argo CD

Argo CD renders charts with `helm template`, which can't read Secrets that already exist in the cluster. So when you leave the web password or MCP token empty, the chart generates a **new random value on every sync**. That logs you out of the web UI, disconnects Claude, and leaves the application permanently `OutOfSync`. With Argo CD, always provide both credentials yourself.

**1. Create the Secrets** in the release's namespace **before** the first sync. The chart only references them; it never creates them:

```bash
# Web UI login: an htpasswd file under the key "htpasswd" (-B = bcrypt).
# htpasswd comes with macOS, or apache2-utils / httpd-tools on Linux.
kubectl -n sdr create secret generic sdrangel-web-users \
  --from-literal=htpasswd="$(htpasswd -nbB admin 'choose-a-strong-password')"

# MCP bearer token under the key "token".
kubectl -n sdr create secret generic sdrangel-mcp-credentials \
  --from-literal=token="$(openssl rand -hex 32)"
```

Don't name them `<release>-web-auth` or `<release>-mcp-token`. Those are the names of the Secrets the chart generates. If Argo CD has already synced one of them, it treats a Secret with that name as its own and deletes it once you switch to `existingSecret`.

**2. Point the chart at them:**

```yaml
web:
  auth:
    existingSecret: sdrangel-web-users        # key "htpasswd"
mcp:
  auth:
    existingSecret: sdrangel-mcp-credentials  # key "token"
```

To keep the Secrets in Git, create the same names and keys as SealedSecrets, SOPS-encrypted Secrets or ExternalSecrets in the same Argo CD application. Alternatively, set `web.auth.password` and `mcp.auth.token` in values, if your values aren't stored in plain text. Either way the chart renders identically on every sync.

If a pod reports `MountVolume.SetUp failed ... secret "..." not found`, the Secret named in `existingSecret` doesn't exist in that namespace yet. Create it, and the pod starts on its next retry.

On uninstall, Argo CD keeps the settings and recordings PVCs, because the chart annotates them `argocd.argoproj.io/sync-options: Delete=false`.

Flux's helm-controller runs a real `helm install`/`upgrade`, so generated credentials work there as they do with the Helm CLI.

## Uninstalling the chart

```bash
helm uninstall sdrangel --namespace sdr
```

The settings and recordings PVCs are annotated `helm.sh/resource-policy: keep`, so uninstalling doesn't delete your presets and recordings. To delete them too:

```bash
kubectl delete pvc -n sdr -l app.kubernetes.io/instance=sdrangel
```

## Preparing the node: udev rules for SDR hardware

`sdrangelsrv` runs as the unprivileged user `sdr` (UID 1000), which belongs to the `plugdev` (GID 46) and `dialout` groups. When it opens a USB device it is subject to the device node's file permissions on the **host**. A privileged container doesn't change that. Without a udev rule, most SDRs show up as owned by `root:root` with mode `0664`, and SDRangel either can't see them or can't open them.

Do the following **on the node the SDR is plugged into**. On a Turing Pi 2 that is the node in slot 4 (see [Scheduling](#scheduling-onto-the-node-with-the-sdr)).

### 1. Check the plugdev group ID

```bash
getent group plugdev
# plugdev:x:46:...
```

GID 46 is the default on Debian, Ubuntu, Raspberry Pi OS and Armbian, and it matches the container. If your node uses a different GID, or has no `plugdev` group, change `GROUP="plugdev", MODE="0660"` to `MODE="0666"` in the rules below.

### 2. Install the rules

Create `/etc/udev/rules.d/66-sdr.rules`. Keep the sections for your hardware, or keep them all; unused rules do no harm.

```udev
# /etc/udev/rules.d/66-sdr.rules
# USB SDR permissions for containerised SDRangel (container user is in plugdev, GID 46).
# The vendor's own rules often use TAG+="uaccess", which only applies to a
# logged-in desktop user and does nothing on a headless node.

# --- LimeSDR (LimeSDR-USB, LimeSDR Mini v1/v2, LimeNET Micro) ---
SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="6108", GROUP="plugdev", MODE="0660", SYMLINK+="limesdr-%k"
SUBSYSTEM=="usb", ATTR{idVendor}=="0403", ATTR{idProduct}=="601f", GROUP="plugdev", MODE="0660", SYMLINK+="limesdr-%k"
SUBSYSTEM=="usb", ATTR{idVendor}=="04b4", ATTR{idProduct}=="8613", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="04b4", ATTR{idProduct}=="00f1", GROUP="plugdev", MODE="0660"

# --- RTL-SDR (RTL2832U dongles, RTL-SDR Blog V3/V4, Nooelec) ---
SUBSYSTEM=="usb", ATTR{idVendor}=="0bda", ATTR{idProduct}=="2838", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="0bda", ATTR{idProduct}=="2832", GROUP="plugdev", MODE="0660"

# --- HackRF One / Jawbreaker / rad1o ---
SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="6089", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="604b", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="cc15", GROUP="plugdev", MODE="0660"

# --- Airspy R2 / Mini ---
SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="60a1", GROUP="plugdev", MODE="0660"

# --- Airspy HF+ / HF+ Discovery ---
SUBSYSTEM=="usb", ATTR{idVendor}=="03eb", ATTR{idProduct}=="800c", GROUP="plugdev", MODE="0660"

# --- SDRplay RSP1, RSP1A, RSP1B, RSP2, RSPduo, RSPdx (all SDRplay products) ---
SUBSYSTEM=="usb", ATTR{idVendor}=="1df7", GROUP="plugdev", MODE="0660"

# --- ADALM-Pluto (PlutoSDR), normal and DFU modes ---
SUBSYSTEM=="usb", ATTR{idVendor}=="0456", ATTR{idProduct}=="b673", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="0456", ATTR{idProduct}=="b674", GROUP="plugdev", MODE="0660"

# --- Nuand bladeRF 1.0 / 2.0 micro (and legacy bootloader) ---
SUBSYSTEM=="usb", ATTR{idVendor}=="2cf0", ATTR{idProduct}=="5246", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="2cf0", ATTR{idProduct}=="5250", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="6066", GROUP="plugdev", MODE="0660"

# --- Ettus / NI USRP B200, B210, B200mini, B205mini ---
SUBSYSTEM=="usb", ATTR{idVendor}=="2500", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="3923", ATTR{idProduct}=="7813", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="3923", ATTR{idProduct}=="7814", GROUP="plugdev", MODE="0660"

# --- FUNcube Dongle Pro / Pro+ (also an audio device) ---
SUBSYSTEM=="usb", ATTR{idVendor}=="04d8", ATTR{idProduct}=="fb56", GROUP="plugdev", MODE="0660"
SUBSYSTEM=="usb", ATTR{idVendor}=="04d8", ATTR{idProduct}=="fb31", GROUP="plugdev", MODE="0660"
```

> **Tip:** `lsusb` on the node prints each device as `ID vvvv:pppp`. If your SDR isn't listed above, add a line with its vendor and product IDs.

### 3. Reload udev and re-plug the SDR

```bash
sudo udevadm control --reload-rules
sudo udevadm trigger
# Unplug and re-plug the SDR, then check the device node's group and mode:
lsusb                                   # note the Bus and Device numbers
ls -l /dev/bus/usb/<bus>/<device>       # expect crw-rw---- root plugdev
```

### 4. RTL-SDR only: stop the DVB-T driver claiming the dongle

The Linux kernel treats RTL2832U dongles as TV tuners and grabs them before SDRangel can. Blacklist the driver:

```bash
cat <<'EOF' | sudo tee /etc/modprobe.d/blacklist-rtl-sdr.conf
blacklist dvb_usb_rtl28xxu
blacklist rtl2832
blacklist rtl2830
EOF
sudo modprobe -r dvb_usb_rtl28xxu 2>/dev/null || true
```

### 5. High sample rates: enlarge the USB buffer (LimeSDR, Airspy, USRP, HackRF)

Linux limits USB buffer memory to 16 MB by default. At high sample rates that causes dropped samples or `LIBUSB_ERROR_NO_MEM`. Remove the limit by setting `usbfs_memory_mb` to `0`. A `systemd-tmpfiles` rule applies it at every boot on any systemd-based distribution, whatever the bootloader:

```bash
echo 'w /sys/module/usbcore/parameters/usbfs_memory_mb - - - - 0' | \
  sudo tee /etc/tmpfiles.d/usbfs-memory.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/usbfs-memory.conf   # apply now, without a reboot
cat /sys/module/usbcore/parameters/usbfs_memory_mb                 # expect 0
```

> **Why not `sysctl.conf`?** `sysctl` only manages settings under `/proc/sys`. `usbfs_memory_mb` is a parameter of the `usbcore` kernel module and lives under `/sys/module`, so `sysctl.conf` and `/etc/sysctl.d/` can't set it. Nor does `options usbcore usbfs_memory_mb=0` in `/etc/modprobe.d/` help on most kernels, including Raspberry Pi and RK1 ones: there `usbcore` is built in, not a loadable module, so modprobe options are never read.

### Network SDRs

PlutoSDR (over its USB Ethernet gadget, `ip:192.168.2.1`), HermesLite/Metis, RTL-TCP and SDRangel Remote Sink sources are reached over the network. They don't need USB access. Metis-style broadcast discovery needs `hostNetwork: true`. Read the warning in [Security model](#security-model) first.

## Scheduling onto the node with the SDR

A USB SDR is physically attached to one node, so the pod must run there. Label that node yourself, with whatever describes the hardware, and select on the label. That keeps the chart free of any hardware assumptions:

```bash
kubectl label node <node-name> sdr.example.com/attached=limesdr
```

```yaml
nodeSelector:
  sdr.example.com/attached: limesdr
```

### Example: Turing Pi 2

On the Turing Pi 2, the board's USB 3.0 controller (VL805) is wired only to the node in **slot 4**. That covers the two rear blue USB 3.0 ports and the internal USB 3.0 front-panel header. A LimeSDR, Airspy or other high-bandwidth SDR belongs on those ports, so the pod has to run on node 4:

```bash
kubectl get nodes -o wide               # find the node in slot 4, e.g. turing-node4
kubectl label node turing-node4 sdr.example.com/attached=limesdr
```

```yaml
nodeSelector:
  sdr.example.com/attached: limesdr
```

Matching on `kubernetes.io/hostname: turing-node4` works as well, but a hardware label stays correct if you rename or reflash nodes. On the Turing Pi 2.5, check the board documentation for which node owns the USB ports.

To keep other workloads off the SDR node (DSP is CPU hungry), taint it and tolerate the taint:

```bash
kubectl taint node turing-node4 sdr.example.com/dedicated=true:NoSchedule
```

```yaml
tolerations:
  - key: sdr.example.com/dedicated
    operator: Equal
    value: "true"
    effect: NoSchedule
```

The web gateway is a separate, lightweight pod that runs anywhere, subject to the arm64 note under [Prerequisites](#prerequisites). Use `web.nodeSelector` to place it.

## Example configurations

### Web UI behind an ingress with TLS

```yaml
nodeSelector:
  sdr.example.com/attached: limesdr

web:
  ingress:
    enabled: true
    className: nginx          # or traefik
    annotations:
      cert-manager.io/cluster-issuer: letsencrypt   # if you use cert-manager
      # ingress-nginx only: allow preset uploads and long API calls
      nginx.ingress.kubernetes.io/proxy-body-size: 16m
      nginx.ingress.kubernetes.io/proxy-read-timeout: "300"
    hosts:
      - host: sdrangel.home.arpa
        paths:
          - path: /
            pathType: Prefix
    tls:
      - secretName: sdrangel-tls
        hosts:
          - sdrangel.home.arpa
```

Open `https://sdrangel.home.arpa/`, log in as `admin` with the generated password (the install notes show how to read it), and click **Validate**. The API URL is pre-set to `https://sdrangel.home.arpa/sdrangel`.

No ingress controller? Use `web.service.type: LoadBalancer` with `web.service.loadBalancerSourceRanges`.

### MCP server on your LAN for Claude Desktop (recommended layout)

```yaml
mcp:
  service:
    type: LoadBalancer
    annotations:
      metallb.io/loadBalancerIPs: 192.168.1.240   # MetalLB: a fixed address to configure Claude with
    loadBalancerSourceRanges:
      - 192.168.1.0/24          # your LAN only
    externalTrafficPolicy: Local  # keep client IPs so the source ranges really apply

networkPolicy:
  enabled: true
  mcpFrom:
    - ipBlock:
        cidr: 192.168.1.0/24
```

This gives three layers of protection: the bearer token, the load balancer source ranges, and a NetworkPolicy. A plain `LoadBalancer` Service also keeps the MCP server off your ingress controller. If your ingress controller is reachable from the internet, a mistaken DNS record or ingress rule can't then expose MCP.

### MCP server through an ingress, LAN only

Prefer the LoadBalancer layout above. If you must use an ingress, add your controller's IP allowlist and never point a public DNS name at it:

```yaml
mcp:
  ingress:
    enabled: true
    className: nginx
    annotations:
      # ingress-nginx
      nginx.ingress.kubernetes.io/whitelist-source-range: 192.168.1.0/24
      nginx.ingress.kubernetes.io/proxy-buffering: "off"      # MCP streams responses
      nginx.ingress.kubernetes.io/proxy-read-timeout: "3600"
      # Traefik instead: reference an ipAllowList Middleware you create yourself
      # traefik.ingress.kubernetes.io/router.middlewares: sdr-lan-only@kubernetescrd
    hosts:
      - host: sdrangel-mcp.home.arpa
        paths:
          - path: /mcp
            pathType: Prefix
```

<details>
<summary>Traefik <code>ipAllowList</code> Middleware example</summary>

```yaml
apiVersion: traefik.io/v1alpha1
kind: Middleware
metadata:
  name: lan-only
  namespace: sdr
spec:
  ipAllowList:
    sourceRange:
      - 192.168.1.0/24
```

</details>

Client source IPs only reach the controller if its own Service uses `externalTrafficPolicy: Local` (or the PROXY protocol). Otherwise every request appears to come from a node IP, and an allowlist of your LAN will let everything through.

### Share the SDR with other apps (Remote TCP)

```yaml
sdrangel:
  remoteTcp:
    enabled: true
    port: 1234
    hwType: LimeSDR     # required unless serial is set
    # serial: 1D3AC1234567   # pick one of several devices of the same type
```

sdrangelsrv needs to know which device to share: set `hwType`, `serial`, or both. If neither is set, the chart stops the install with an error rather than letting the server fail at startup. To find the right values, install once without Remote TCP and list the devices the server sees:

```bash
kubectl -n sdr exec deploy/sdrangel -c sdrangelsrv -- python3 -c \
  "import json,urllib.request; [print(d['hwType'], d.get('serial','')) for d in json.load(urllib.request.urlopen('http://127.0.0.1:8091/sdrangel/devices?direction=0'))['devices']]"
```

Use the `hwType` and `serial` from the line for your physical SDR. Built-in virtual sources such as `FileInput`, `TestSource` and `RemoteInput` are listed too.

The sink gets its own Service, `<release>-remote-tcp`, separate from the REST API, so putting it on your LAN never exposes the API. It's ClusterIP by default. To reach it from SDR++, GQRX or another SDRangel on your LAN:

```yaml
sdrangel:
  remoteTcp:
    enabled: true
    hwType: LimeSDR
    service:
      type: LoadBalancer
      loadBalancerSourceRanges: [192.168.1.0/24]   # your LAN only
      externalTrafficPolicy: Local
```

Like the REST API, the Remote TCP protocol has **no authentication**, and a connected client can retune the SDR. That also changes what the web UI and Claude are hearing. Keep it on your LAN, and with `networkPolicy.enabled` set `networkPolicy.remoteTcpFrom` to your LAN as well.

**Protocol:** the sink speaks SDRangel's own protocol (`SDRA`) by default, which SDRangel's Remote TCP Input understands. Plain `rtl_tcp` clients such as SDR++ and GQRX need the `RTL0` protocol. Set the channel's `protocol` to `0` in the web UI, or ask Claude over MCP.

**Sample rates:** the sink resamples the device's rate down to its `channelSampleRate` on a single CPU thread. Choose rates related by a power of two, e.g. a 4.096 MS/s device into a 2.048 MS/s sink (an exact /2). A non-integer ratio such as 5 MS/s into 2.048 MS/s costs far more CPU. On a small ARM core it can't keep up: the log fills with `SampleSinkFifo: (RemoteTCPSink [0:0]) overflow`, and clients connect but receive nothing. See also [CPU affinity](#cpu-affinity-on-biglittle-boards).

**Sample depth:** on its own, the sink sends 8-bit samples. This image is a 16-bit build, and on a quiet band the signal is smaller than one 8-bit step, so every sample rounds to zero: clients connect and buffer but show a flat spectrum at about -380 dB, while strong signals such as a DAB multiplex still come through. The chart sets `sdrangel.remoteTcp.sampleBits: 16` by default, applied by the [launcher](#keeping-settings-across-restarts) at every start. At 16 bits a 2.048 MS/s stream is about 65 Mbit/s before compression, twice the 8-bit rate. If you need 8-bit for bandwidth (Wi-Fi, WAN), set `sampleBits: 8` and raise the sink's `gain`, which is applied before the samples are rounded.

> **Precaution:** changing the Remote TCP sink's settings while its device is running has been seen to leave clients without data, and deleting the channel once hung the server until the pod restarted. Stopping the device first, waiting for `idle`, then changing settings is safer. The chart's [startup settings](#keeping-settings-across-restarts) follow this order.

### Share one LAN IP between the MCP server and Remote TCP (MetalLB)

The MCP server (port 8092) and the Remote TCP sink (port 1234) can share a single LoadBalancer IP, so they don't use up two LAN addresses. With MetalLB, give both Services the same sharing key and the same requested IP:

```yaml
mcp:
  service:
    type: LoadBalancer
    externalTrafficPolicy: Local
    loadBalancerSourceRanges: [192.168.1.0/24]
    annotations:
      metallb.io/allow-shared-ip: sdrangel
      metallb.io/loadBalancerIPs: 192.168.1.244

sdrangel:
  remoteTcp:
    enabled: true
    hwType: LimeSDR
    service:
      type: LoadBalancer
      externalTrafficPolicy: Local
      loadBalancerSourceRanges: [192.168.1.0/24]
      annotations:
        metallb.io/allow-shared-ip: sdrangel
        metallb.io/loadBalancerIPs: 192.168.1.244
```

MetalLB's rules for sharing: the same `allow-shared-ip` value, no port used twice, and, with `externalTrafficPolicy: Local`, Services that select the same pods. Both of these point at the sdrangelsrv pod, so `Local` works and the source ranges see real client IPs. MetalLB 0.14 and later prefer these `metallb.io/` annotations; the older `metallb.universe.tf/` names still work but are deprecated.

> **k3s users:** if MetalLB serves your LoadBalancers, start the k3s servers with `--disable=servicelb`, or put `disable: [servicelb]` in `/etc/rancher/k3s/config.yaml`. Otherwise k3s's built-in ServiceLB also handles every LoadBalancer Service. It opens the port on every node's own IP, bypassing `loadBalancerSourceRanges`, and fights MetalLB over the Service's address.

### Persistent recordings on NFS

```yaml
persistence:
  captures:
    enabled: true
    storageClass: nfs-client
    accessModes: [ReadWriteMany]
    size: 100Gi
```

## Security model

| Surface | Authentication | Default exposure |
| --- | --- | --- |
| SDRangel REST API (`:8091`) | **None**: SDRangel has no API authentication | ClusterIP only |
| Web UI + API proxy | HTTP basic auth, on the gateway | ClusterIP only; ingress optional |
| MCP server (`:8092`) | Bearer token (generated, 48 characters) | ClusterIP only |

**The REST API.** Anything that can reach port 8091 has full control of your radio, including transmitting on transmit-capable hardware such as the LimeSDR, HackRF, PlutoSDR or USRP. The chart never exposes it outside the cluster unless you change `service.type` or enable `hostNetwork`. Browsers reach it only through the authenticated gateway. The gateway also strips the browser's `Authorization` header before proxying. Enable `networkPolicy.enabled` so only the gateway can reach the API from inside the cluster too.

**Why basic auth on the gateway?** SDRangelCli has no authentication of its own. Basic auth on a two-container nginx gateway protects both the UI and the API proxy behind it. It needs no extra controllers, CRDs or identity services, and it works the same behind ingress-nginx, Traefik, a LoadBalancer or a port-forward. nginx checks a SHA-512 crypt hash, which an init container builds from the password when the pod starts. Hashing in the pod rather than in the chart keeps the rendered manifests identical from one render to the next, which [Argo CD needs](#deploying-with-argo-cd). If you set no password, `helm install` generates one and `helm upgrade` keeps it. Changing `web.auth.password` restarts the gateway pod so the new password takes effect.

- **Always use TLS** when you go through an ingress. Basic auth sends the password with every request, and on plain HTTP anyone on your network can read it.
- **Several users:** create your own htpasswd Secret (bcrypt is supported) and point `web.auth.existingSecret` at it. Changes to that Secret reach nginx within about a minute, without a restart:

  ```bash
  htpasswd -cB htpasswd alice && htpasswd -B htpasswd bob
  kubectl -n sdr create secret generic sdrangel-users --from-file=htpasswd
  ```

- **Single sign-on:** if your ingress already authenticates (oauth2-proxy, Authelia, Authentik, Traefik `basicAuth`, ingress-nginx `auth-type`), set `web.auth.enabled=false` to avoid a second password prompt.

**The MCP server.** An MCP client can change anything in SDRangel. That includes transmitting, and writing recordings to the captures volume, though nowhere else. To keep it safe:

- The chart **requires a token** whenever MCP is reachable from outside the pod. Disabling the token is refused unless the Service stays ClusterIP, with no ingress and no `hostNetwork`.
- Keep it on your LAN with `loadBalancerSourceRanges` and `networkPolicy.mcpFrom`. **Never publish it on the internet.**
- SDRangel only accepts browser requests that carry a `localhost` `Origin` header. Web pages can't drive it, even from inside your network.
- To rotate the token, change the Secret: `helm upgrade --set mcp.auth.token=...`, or edit your `existingSecret`. The sidecar applies the new token within `mcp.configurator.interval` seconds, plus the kubelet's Secret sync delay (up to a minute), with no restart.

**Privileged mode and USB.** Kubernetes only lets a container open host device nodes if it is privileged, or if a [device plugin](https://kubernetes.io/docs/concepts/extend-kubernetes/compute-storage-net/device-plugins/) grants them. The chart therefore runs `sdrangelsrv` privileged when `usb.enabled=true`, as the upstream `docker run --privileged` does. To avoid privileged mode, install a USB device plugin such as [squat/generic-device-plugin](https://github.com/squat/generic-device-plugin) and use something like:

```yaml
usb:
  enabled: false            # the device plugin injects the device instead
resources:
  limits:
    squat.ai/limesdr: 1     # whatever resource name your device plugin advertises
```

When the container isn't privileged, the chart also sets `allowPrivilegeEscalation: false`, because the upstream image gives the `sdr` user passwordless `sudo`.

## Connecting Claude Desktop to the MCP server

Claude Desktop runs local MCP servers over stdio, so it reaches the cluster through a small local bridge. That keeps all traffic on your LAN: Claude Desktop on your computer talks to the cluster directly.

> **Don't use "Add custom connector"** (Settings → Connectors) for this. Custom connectors are reached from Anthropic's cloud, not from your computer, so they would need the MCP server published on the internet. That is exactly what this chart is set up to prevent.

**1. Get the address and token:**

```bash
kubectl -n sdr get svc sdrangel-mcp            # EXTERNAL-IP when using a LoadBalancer
kubectl -n sdr get secret sdrangel-mcp-token -o jsonpath='{.data.token}' | base64 -d; echo
# With mcp.auth.existingSecret, read your own Secret instead, e.g. sdrangel-mcp-credentials
```

**2. Check that the server answers.** A `200` means the token is accepted; `401` means it isn't:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://192.168.1.240:8092/mcp \
  -H "Authorization: Bearer <token>" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

**3. Edit `claude_desktop_config.json`** (Claude Desktop → Settings → Developer → Edit Config):

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

**Option A: `mcp-remote` (needs Node.js; no SDRangel install needed)**

```json
{
  "mcpServers": {
    "sdrangel": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "http://192.168.1.240:8092/mcp",
        "--allow-http",
        "--header",
        "Authorization:${SDRANGEL_AUTH}"
      ],
      "env": {
        "SDRANGEL_AUTH": "Bearer <token>"
      }
    }
  }
}
```

`--allow-http` is needed because the MCP server speaks plain HTTP. That is acceptable on a trusted home LAN. On a network you don't trust, use the TLS ingress layout and an `https://` URL instead. The header is written without a space after the colon, with the token in `env`, because Claude Desktop on Windows mangles arguments that contain spaces.

**Option B: SDRangel's own `sdrangel-mcp-bridge`** (ships with SDRangel 8.x desktop installs)

```json
{
  "mcpServers": {
    "sdrangel": {
      "command": "/path/to/sdrangel-mcp-bridge",
      "args": ["--host", "192.168.1.240", "--port", "8092", "--token", "<token>"]
    }
  }
}
```

The bundled `.mcpb` Claude extension can't do this, because it only lets you set the port and assumes `127.0.0.1`.

**4. Restart Claude Desktop.** Then ask it something like *"What's running in SDRangel?"* or *"Listen to 145.500 MHz in NFM"*.

**Claude Code** connects over HTTP directly:

```bash
claude mcp add --transport http sdrangel http://192.168.1.240:8092/mcp \
  --header "Authorization: Bearer <token>"
```

## Tuning and operations

### FFTW wisdom (strongly recommended)

Without a wisdom file, SDRangel benchmarks FFT algorithms the first time it needs each FFT size. On arm64 that takes about **two minutes per size**, and **the REST API, web UI and MCP server all stop responding meanwhile**. You see it at startup as soon as a device set is created (e.g. by Remote TCP or `startOnLaunch`), and again whenever a channel needs a new FFT size. The server log shows `no FFTW wisdom file`, followed by `creating FFTW plan (n=1024,forward) took 125162 ms`.

A wisdom file makes planning instant (1 ms instead of 125 seconds in testing). Generate it once into the persistent settings volume. It takes about two minutes per size, so expect around half an hour for the set below. Run it in the background so a dropped `kubectl` session doesn't stop it:

```bash
kubectl -n sdr exec deploy/sdrangel -c sdrangelsrv -- sh -c 'nohup sh -c "\
  fftwf-wisdom -n -o /home/sdr/.config/fftw-wisdom.new \
    128 256 512 1024 2048 4096 b128 b256 b512 b1024 b2048 b4096 && \
  mv /home/sdr/.config/fftw-wisdom.new /home/sdr/.config/fftw-wisdom" \
  > /tmp/fftw-wisdom.log 2>&1 &'
# Done when this file exists:
kubectl -n sdr exec deploy/sdrangel -c sdrangelsrv -- ls -l /home/sdr/.config/fftw-wisdom

helm upgrade sdrangel chrisfu/sdrangel -n sdr --reuse-values \
  --set sdrangel.fftwWisdomFile=/home/sdr/.config/fftw-wisdom
```

Use the default PATIENT mode as shown. Wisdom made with the faster `-m` (MEASURE) mode is ignored, because SDRangel plans in PATIENT mode. If the pod restarts while generation is running, it stops; run it again.

### Keeping settings across restarts

sdrangelsrv doesn't recreate its device sets when it restarts, and `--remote-tcp` builds its device set with default settings every time. For a LimeSDR that means antenna input 0 (none), so it receives nothing. Presets you save at runtime live only in SDRangel's memory until a clean shutdown writes them to the settings volume.

To have the radio come back the same way after every restart, describe it in `sdrangel.startup`. The container's launcher applies it each time sdrangelsrv starts. It stops the device, waits until it reports idle, applies the settings, then starts it again:

```yaml
sdrangel:
  remoteTcp:
    enabled: true
    hwType: LimeSDR
  startup:
    deviceSettings:                # REST API names for the device's settings
      antennaPath: 3               # LimeSDR Mini: 3 = LNAW (wideband)
      gain: 40
      gainMode: 0                  # manual
      centerFrequency: 227360000   # DAB 12C
      devSampleRate: 4096000
      lpfBW: 3000000
    channels:
      - index: 0                   # the Remote TCP sink
        settings:
          channelSampleRate: 2048000   # sampleBits comes from remoteTcp.sampleBits
          protocol: 1              # SDRangel (SDRA); 0 = RTL0 for rtl_tcp clients
```

Settings are merged over the current ones, using the names the REST API and MCP use. To see them, read `GET /sdrangel/deviceset/0/device/settings` and `GET /sdrangel/deviceset/0/channel/0/settings`, or ask Claude for the current settings. You can also load a saved preset first, with `startup.preset: {group: RemoteTCP, name: "DAB Manchester 12C", type: R}`. But values are versioned with your chart and presets aren't, so `deviceSettings` and `channels` suit GitOps better.

With Remote TCP enabled, the launcher also checks that device set 0 really opened `remoteTcp.hwType`. If the SDR wasn't found, for example because the previous pod hadn't yet released it, the launcher exits and Kubernetes restarts the container. Without Remote TCP, set `startup.requireDeviceHwType` to get the same check, or set it to `-` to turn the check off.

The launcher logs each step with a `[launcher]` prefix: `kubectl -n sdr logs deploy/sdrangel -c sdrangelsrv | grep launcher`.

If a bad saved configuration stops the server from starting, run once with `sdrangel.scratch=true`.

### CPU affinity on big.LITTLE boards

Many ARM boards mix fast and slow cores: the RK3588 (Turing Pi RK1, Orange Pi 5, Rock 5) has four Cortex-A76 and four Cortex-A55. Linux may keep a busy SDRangel DSP thread on a slow core, where it runs out of headroom well before a fast core would. In testing on an RK3588, the Remote TCP sink's thread used 66% of an A55 core, but 35% of an A76 core for the same work.

Each SDRangel channel does its DSP on one thread, so a busy channel can't use more than one core. Giving the pod more cores doesn't help that channel, but putting it on a faster core does. To pin sdrangelsrv to the fast cores, find them first, then set `sdrangel.cpuAffinity`:

```bash
# On the node: higher capacity = faster core. On RK3588, cpu4-7 are the A76s.
grep . /sys/devices/system/cpu/cpu*/cpu_capacity
```

```yaml
sdrangel:
  cpuAffinity: "4-7"
```

The chart runs sdrangelsrv under `taskset -c 4-7`, so all its threads, including channels added later, stay on those cores. Other pods can still use them; this only restricts SDRangel. Leave `cpuAffinity` empty on boards whose cores are all the same.

### Log volume

SDRangel logs at `debug` level by default, and at that level its web server logs two or three lines for every request. The chart's health checks and the MCP server's polling alone add up to about 3.5 MB a day. The chart sets `sdrangel.logLevel: info`, which drops those lines but keeps startup, device and error messages. The launcher applies it as soon as the REST API answers, so the first seconds of each start, including plugin loading, can still log at the level SDRangel last saved. When troubleshooting, set `logLevel: debug`; to change it without a restart, `PUT /sdrangel/logging` with `{"consoleLevel": "debug"}`.

The kubelet, not the chart, caps how much log a container keeps on the node. k3s keeps up to 5 files of 10 MiB per container by default. On a node with little storage, lower that in `/etc/rancher/k3s/config.yaml` and restart k3s:

```yaml
kubelet-arg:
  - container-log-max-size=2Mi
  - container-log-max-files=3
```

### Resources

DSP load grows with sample rate and channel count. Start with something like `requests: {cpu: 500m, memory: 256Mi}` and watch `kubectl top pod`. Leave CPU limits off: CFS throttling causes sample drops and audio glitches.

## Troubleshooting

| Symptom | Things to check |
| --- | --- |
| The pod is `Pending` | The `nodeSelector` doesn't match any node: `kubectl get nodes --show-labels`. Or no storage class can satisfy the PVC: `kubectl get pvc -n sdr`. |
| `exec format error` | The pod landed on an `amd64` node. The upstream images are arm64 only. |
| `hostPath type check failed: /dev/bus/usb` | The node has no USB bus (e.g. a VM). Set `usb.enabled=false` or move the pod. |
| SDR not listed | Run the device check from the install notes. Check on the node: `lsusb`, `ls -l /dev/bus/usb/*/*`, and the udev rules above. RTL-SDR: check the DVB driver blacklist. LimeSDR: try a USB 3 port and a better cable. |
| Samples drop or `LIBUSB_ERROR_NO_MEM` | Raise `usbfs_memory_mb` (above), lower the sample rate, remove CPU limits. |
| Web UI says it can't reach SDRangel | Click **Validate**. Check `kubectl logs -n sdr deploy/sdrangel-web -c sdrangelcli` for the patch message. If the patch failed (a newer SDRangelCli build), enter `https://<host>/sdrangel` in the UI by hand. |
| Argo CD: `spec.rules[0].http.paths: Required value` | Fixed in this chart version: a host with no `paths` now defaults to `/`. Upgrade the chart. |
| `MountVolume.SetUp failed ... secret "..." not found` | The Secret named in `web.auth.existingSecret` or `mcp.auth.existingSecret` doesn't exist in the release's namespace. Create it; see [Deploying with Argo CD](#deploying-with-argo-cd). |
| Argo CD: always `OutOfSync`, password or token keeps changing | Set the credentials yourself; see [Deploying with Argo CD](#deploying-with-argo-cd). |
| Browser keeps asking for the password | Check the username and password from the install notes. With `existingSecret`, the key must hold a valid htpasswd file. |
| MCP returns `401` | Check that the token matches the Secret. Use `Authorization: Bearer <token>`. |
| MCP refuses connections | `kubectl logs -n sdr deploy/sdrangel -c mcp-configurator`. Check `networkPolicy.mcpFrom` and `loadBalancerSourceRanges`, and whether the load balancer preserves client IPs (`externalTrafficPolicy: Local`). |
| ALSA/PulseAudio warnings in the logs | Harmless. Headless SDRangel needs no local sound card. Use the Remote Sink or audio-over-UDP features to send audio elsewhere. |
| API, web UI and MCP stop responding for minutes (MCP sidecar logs `waiting for SDRangel: timed out`) | SDRangel is planning FFTs without a wisdom file. Generate one; see [FFTW wisdom](#fftw-wisdom-strongly-recommended). |
| Settings lost after a restart | Device sets aren't restored, and `--remote-tcp` starts from defaults. Put the settings in [`sdrangel.startup`](#keeping-settings-across-restarts). Keep `persistence.config.enabled=true` for SDRangel's own settings, which it saves on a clean shutdown. |
| `Failed to find device with hwType "LimeSDR"` after a restart | The SDR was still being released by the previous pod. With Remote TCP (or `sdrangel.startup.requireDeviceHwType`) set, the launcher exits after 30 seconds and Kubernetes restarts the container until the SDR opens. `sdrangel.startup.delaySeconds: 10` can avoid the first failure. |
| Remote TCP clients connect but get no samples; `RemoteTCPSink [0:0]) overflow` floods the log | The sink can't keep up. Use a power-of-two rate ratio, lower the device rate, or pin to fast cores; see [Share the SDR with other apps](#share-the-sdr-with-other-apps-remote-tcp). |
| Remote TCP clients connect and buffer, but the spectrum is flat at about -380 dB, the waterfall is blank and demodulators read -150 dB; strong signals such as DAB work | The sink is sending 8-bit samples and weak signals round to zero. Set `sdrangel.remoteTcp.sampleBits: 16` (the default), or raise the sink's gain. A raw `nc` test on the port looks stalled here because zeros compress to almost nothing, so don't use its throughput as a health check. |
| The API stops answering after deleting or reconfiguring a Remote TCP channel | This has been seen once with sdrangelsrv 8.2; see the precaution above. The liveness probe restarts the container after 5 minutes, or delete the pod. |

## Parameters

Generated from `values.yaml` with [helm-docs](https://github.com/norwoodj/helm-docs).

### Common

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| nameOverride | string | `""` | Override the chart name used in resource names. |
| fullnameOverride | string | `""` | Override the full resource name prefix. |
| commonLabels | object | `{}` | Labels added to every resource the chart creates. |
| image.repository | string | `"ghcr.io/chrisfu/sdrangelsrv"` | sdrangelsrv image repository. `f4exb06/sdrangelsrv` (with `tag: v8.2.0`) is the upstream image. |
| image.tag | string | `""` | sdrangelsrv image tag. Defaults to `v` + the chart appVersion. |
| image.pullPolicy | string | `"IfNotPresent"` | Image pull policy. |
| imagePullSecrets | list | `[]` | Image pull secrets for private registries, e.g. `[{name: my-registry}]`. |

### SDRangel server

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| sdrangel.apiPort | int | `8091` | Port the SDRangel REST API listens on inside the pod. |
| sdrangel.startOnLaunch | bool | `false` | Start all devices and features once the saved configuration has loaded (`--start`). |
| sdrangel.scratch | bool | `false` | Ignore any saved configuration and start from scratch (`--scratch`). Useful for recovery. |
| sdrangel.soapy | bool | `false` | Enable SoapySDR device support (`--soapy`). |
| sdrangel.fftwWisdomFile | string | `""` | Path inside the container to an FFTW wisdom file (`-w`). Generating one speeds up FFTs on small ARM boards. See the README. |
| sdrangel.logLevel | string | `"info"` | Lowest level sdrangelsrv logs to stdout: `debug`, `info`, `warning` or `error`. At `debug`, every probe and API call logs two or three lines. Applied by the launcher at every start; `""` keeps SDRangel's saved setting. |
| sdrangel.remoteTcp.enabled | bool | `false` | Start the Remote TCP sink (`--remote-tcp`). |
| sdrangel.remoteTcp.port | int | `1234` | Port the Remote TCP sink listens on inside the pod. |
| sdrangel.remoteTcp.hwType | string | `""` | Hardware type to share, e.g. `LimeSDR`, `RTLSDR`, `HackRF`, `SDRplayV3`, `AirspyHF`. Required unless `serial` is set: sdrangelsrv will not start with neither. |
| sdrangel.remoteTcp.serial | string | `""` | Serial number of the device to share. Required unless `hwType` is set; use it to pick one of several devices of the same type. |
| sdrangel.remoteTcp.sampleBits | int | `16` | Bits per I/Q sample the Remote TCP sink sends: 8, 16, 24 or 32. This image is a 16-bit build: at 8 bits, weak signals round to zero and clients see a flat spectrum (see "Sample depth" in the README). 16 roughly doubles LAN bandwidth; for Wi-Fi or WAN clients use 8 and raise the sink's gain. |
| sdrangel.remoteTcp.service.type | string | `"ClusterIP"` | Remote TCP service type, e.g. `LoadBalancer` for SDR++/GQRX clients on your LAN. |
| sdrangel.remoteTcp.service.port | int | `1234` | Remote TCP service port. |
| sdrangel.remoteTcp.service.nodePort | string | `""` | Node port when type is NodePort. |
| sdrangel.remoteTcp.service.loadBalancerIP | string | `""` | Request a specific load balancer IP (deprecated in Kubernetes; prefer your load balancer's annotation). |
| sdrangel.remoteTcp.service.loadBalancerSourceRanges | list | `[]` | Only accept connections from these CIDRs, e.g. your LAN. |
| sdrangel.remoteTcp.service.externalTrafficPolicy | string | `""` | `Local` preserves client source IPs, so source ranges and NetworkPolicy see the real client. |
| sdrangel.remoteTcp.service.annotations | object | `{}` | Service annotations, e.g. MetalLB `allow-shared-ip` and `loadBalancerIPs`. |
| sdrangel.cpuAffinity | string | `""` | Pin sdrangelsrv to these CPUs with `taskset`, e.g. `"4-7"`. Empty leaves scheduling to the kernel. On big.LITTLE boards (RK3588, ...) pinning to the big cores can halve DSP load; see "CPU affinity" in the README. |
| sdrangel.startup.delaySeconds | int | `0` | Seconds to wait before starting sdrangelsrv, e.g. to let a USB SDR settle after the previous pod released it. |
| sdrangel.startup.timeoutSeconds | int | `900` | Seconds to wait for the API and the device set before giving up (FFT planning without wisdom can take minutes). |
| sdrangel.startup.deviceSet | int | `0` | Device set the settings below apply to (0 = the first, R0). |
| sdrangel.startup.requireDeviceHwType | string | `""` | Exit, so Kubernetes restarts the container, if the device set did not open this SDR, e.g. `LimeSDR`. Empty uses `sdrangel.remoteTcp.hwType` when Remote TCP is enabled (no check otherwise); `-` disables the check. |
| sdrangel.startup.preset | object | `{}` | Load a preset into the device set, e.g. `{group: RemoteTCP, name: "DAB Manchester 12C", type: R}`. Presets live only in SDRangel's settings, so prefer `deviceSettings`/`channels` for GitOps. |
| sdrangel.startup.deviceSettings | object | `{}` | Device settings to apply (PATCHed over the current ones), using the REST API's names, e.g. LimeSDR `{antennaPath: 3, gain: 40, devSampleRate: 4096000}`. |
| sdrangel.startup.channels | list | `[]` | Channel settings to apply, by channel index, e.g. `[{index: 0, settings: {channelSampleRate: 2048000, protocol: 1}}]`. |
| sdrangel.startup.startDevice | bool | `true` | Start the device after applying the settings. |
| sdrangel.extraArgs | list | `[]` | Extra command-line arguments for sdrangelsrv. |
| sdrangel.extraEnv | list | `[]` | Extra environment variables for the sdrangelsrv container. |
| usb.enabled | bool | `true` | Mount the node's USB bus into the pod. |
| usb.hostPath | string | `"/dev/bus/usb"` | Host path of the USB bus. |
| usb.privileged | bool | `true` | Run sdrangelsrv privileged. Kubernetes only grants access to device nodes to privileged containers unless you run a device plugin (see the README), so this is required for USB SDRs out of the box. |
| hostNetwork | bool | `false` | Run the sdrangelsrv pod on the host network. Needed for some network SDRs that rely on broadcast discovery (e.g. Metis/HermesLite). WARNING: this binds the unauthenticated REST API to every node interface. |
| dnsPolicy | string | `""` | DNS policy. Defaults to `ClusterFirstWithHostNet` when hostNetwork is true. |
| podAnnotations | object | `{}` | Annotations for the sdrangelsrv pod. |
| podLabels | object | `{}` | Labels for the sdrangelsrv pod. |
| podSecurityContext | object | `{"fsGroup":1000,"fsGroupChangePolicy":"OnRootMismatch","runAsGroup":1000,"runAsUser":1000}` | Pod security context. The upstream image runs as user `sdr` (1000:1000). |
| securityContext | object | `{}` | Container security context, merged with `privileged` from `usb.privileged`. |
| resources | object | `{}` | Resource requests and limits for sdrangelsrv. SDR DSP is CPU hungry: size to your sample rate and number of channels. |
| nodeSelector | object | `{}` | Node labels to schedule sdrangelsrv onto. |
| tolerations | list | `[]` | Tolerations for sdrangelsrv. |
| affinity | object | `{}` | Affinity rules for sdrangelsrv. |
| priorityClassName | string | `""` | Priority class name for sdrangelsrv. |
| terminationGracePeriodSeconds | int | `30` | Grace period so SDRangel can save its settings on shutdown. |
| startupProbe | object | `{"failureThreshold":60,"httpGet":{"path":"/sdrangel","port":"api"},"periodSeconds":5,"timeoutSeconds":5}` | Startup probe for sdrangelsrv. Allows 5 minutes: without an FFTW wisdom file, SDRangel blocks its API for about 2 minutes per FFT size it plans at startup (see the README). |
| livenessProbe | object | `{"failureThreshold":10,"httpGet":{"path":"/sdrangel","port":"api"},"periodSeconds":30,"timeoutSeconds":5}` | Liveness probe for sdrangelsrv. An HTTP check catches a hung main thread; 10 x 30s tolerates FFTW planning, which blocks the API for ~2 minutes per FFT size without wisdom. |
| readinessProbe | object | `{"httpGet":{"path":"/sdrangel","port":"api"},"periodSeconds":15,"timeoutSeconds":5}` | Readiness probe for sdrangelsrv. |
| extraVolumes | list | `[]` | Extra volumes for the sdrangelsrv pod. |
| extraVolumeMounts | list | `[]` | Extra volume mounts for the sdrangelsrv container. |
| service.type | string | `"ClusterIP"` | Service type. Leave as ClusterIP unless you know exactly who can reach it. |
| service.port | int | `8091` | REST API service port. |
| service.annotations | object | `{}` | Service annotations. |
| service.extraPorts | list | `[]` | Extra ports on the service and container, e.g. UDP for Remote Sink/Remote Input. |

### Persistence

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| persistence.config.enabled | bool | `true` | Persist SDRangel settings across restarts. Without it, every restart starts from defaults. |
| persistence.config.existingClaim | string | `""` | Use an existing PVC instead of creating one. |
| persistence.config.storageClass | string | `""` | StorageClass. `""` uses the cluster default, `"-"` disables dynamic provisioning. |
| persistence.config.accessModes | list | `["ReadWriteOnce"]` | Access modes. |
| persistence.config.size | string | `"1Gi"` | Volume size. |
| persistence.config.annotations | object | `{}` | PVC annotations. |
| persistence.captures.enabled | bool | `false` | Persist recordings. When disabled an emptyDir is used. |
| persistence.captures.existingClaim | string | `""` | Use an existing PVC instead of creating one. |
| persistence.captures.storageClass | string | `""` | StorageClass. `""` uses the cluster default, `"-"` disables dynamic provisioning. |
| persistence.captures.accessModes | list | `["ReadWriteOnce"]` | Access modes. |
| persistence.captures.size | string | `"20Gi"` | Volume size. IQ recordings grow quickly. |
| persistence.captures.annotations | object | `{}` | PVC annotations. |

### MCP server

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| mcp.enabled | bool | `true` | Enable the MCP server. It stays ClusterIP until you change `mcp.service`. |
| mcp.port | int | `8092` | Port the MCP server listens on inside the pod. |
| mcp.captureDir | string | `"/home/sdr/Documents/SDRangel/captures"` | Directory MCP recordings are written to. Matches `persistence.captures`. |
| mcp.auth.enabled | bool | `true` | Require a bearer token. Can only be disabled while the MCP server stays ClusterIP with no ingress (e.g. for `kubectl port-forward` only). |
| mcp.auth.token | string | `""` | Bearer token. Leave empty to generate a random one (kept across `helm upgrade`). With Argo CD, set it or use `existingSecret`: see the README. |
| mcp.auth.existingSecret | string | `""` | Use an existing Secret for the token instead. |
| mcp.auth.existingSecretKey | string | `"token"` | Key in the existing Secret that holds the token. |
| mcp.configurator.interval | int | `30` | Seconds between checks that the MCP server is present, configured and running. |
| mcp.configurator.resources | object | `{"limits":{"memory":"64Mi"},"requests":{"cpu":"5m","memory":"16Mi"}}` | Resources for the configurator sidecar. |
| mcp.service.type | string | `"ClusterIP"` | MCP service type. For Claude Desktop on your LAN, use `LoadBalancer` (MetalLB, k3s ServiceLB, ...) together with `loadBalancerSourceRanges`. |
| mcp.service.port | int | `8092` | MCP service port. |
| mcp.service.nodePort | string | `""` | Node port when type is NodePort. |
| mcp.service.loadBalancerIP | string | `""` | Request a specific load balancer IP (deprecated in Kubernetes; prefer your load balancer's annotation). |
| mcp.service.loadBalancerSourceRanges | list | `[]` | Only accept connections from these CIDRs, e.g. your LAN. Strongly recommended. |
| mcp.service.externalTrafficPolicy | string | `""` | `Local` preserves client source IPs, so source ranges and NetworkPolicy see the real client. |
| mcp.service.annotations | object | `{}` | Service annotations, e.g. MetalLB `allow-shared-ip` and `loadBalancerIPs`. |
| mcp.ingress.enabled | bool | `false` | Create an Ingress for the MCP server. |
| mcp.ingress.className | string | `""` | IngressClass name. |
| mcp.ingress.annotations | object | `{}` | Ingress annotations. Put your controller's IP allowlist here. |
| mcp.ingress.hosts | list | `[{"host":"sdrangel-mcp.home.arpa","paths":[{"path":"/mcp","pathType":"Prefix"}]}]` | Ingress hosts. Each entry is `{host, paths}` or a plain hostname; `paths` defaults to `/` (Prefix). |
| mcp.ingress.tls | list | `[]` | TLS configuration. |

### Web UI and gateway

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| web.enabled | bool | `true` | Deploy the web UI. It stays ClusterIP until you enable `web.ingress` or change `web.service`. |
| web.replicaCount | int | `1` | Number of gateway replicas. |
| web.image.repository | string | `"f4exb06/sdrangelcli"` | SDRangelCli image repository. |
| web.image.tag | string | `"v4.0.2"` | SDRangelCli image tag. |
| web.image.pullPolicy | string | `"IfNotPresent"` | Image pull policy. |
| web.patchApiUrl | bool | `true` | Point SDRangelCli at the same-origin API proxy (`<page origin>/sdrangel`) instead of its hard-coded `http://<hostname>:8091`. Disable it to enter the API URL by hand in the UI. |
| web.gateway.image.repository | string | `"nginxinc/nginx-unprivileged"` | nginx gateway image repository. |
| web.gateway.image.tag | string | `"1.29-alpine"` | nginx gateway image tag. |
| web.gateway.image.pullPolicy | string | `"IfNotPresent"` | Image pull policy. |
| web.gateway.port | int | `8080` | Port nginx listens on inside the pod. |
| web.gateway.clientMaxBodySize | string | `"16m"` | Maximum request body size passed to the API, e.g. for uploading presets. |
| web.gateway.extraConfig | string | `""` | Extra nginx directives in the `server {}` block. |
| web.gateway.resources | object | `{"limits":{"memory":"64Mi"},"requests":{"cpu":"10m","memory":"16Mi"}}` | Resources for the nginx gateway. |
| web.auth.enabled | bool | `true` | Require a username and password. Only disable this if something in front (e.g. an oauth2-proxy-protected ingress) already authenticates. |
| web.auth.username | string | `"admin"` | Username. |
| web.auth.password | string | `""` | Password. Leave empty to generate a random one (kept across `helm upgrade`). With Argo CD, set it or use `existingSecret`: see the README. |
| web.auth.existingSecret | string | `""` | Use an existing Secret holding an htpasswd file instead (bcrypt or SHA-512 crypt; allows several users). |
| web.auth.existingSecretKey | string | `"htpasswd"` | Key in the existing Secret holding the htpasswd file. |
| web.podAnnotations | object | `{}` | Annotations for the web pod. |
| web.podLabels | object | `{}` | Labels for the web pod. |
| web.podSecurityContext | object | `{"runAsGroup":101,"runAsNonRoot":true,"runAsUser":101,"seccompProfile":{"type":"RuntimeDefault"}}` | Pod security context for the web pod. 101 is nginx-unprivileged's user; it also runs the SDRangelCli copy step. |
| web.securityContext | object | `{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]},"readOnlyRootFilesystem":true}` | Container security context for the web containers. |
| web.nodeSelector | object | `{}` | Node labels for the web pod. Upstream SDRangelCli images are arm64 only, so on mixed clusters you may want `kubernetes.io/arch: arm64`. |
| web.tolerations | list | `[]` | Tolerations for the web pod. |
| web.affinity | object | `{}` | Affinity rules for the web pod. |
| web.service.type | string | `"ClusterIP"` | Web service type. |
| web.service.port | int | `80` | Web service port. |
| web.service.nodePort | string | `""` | Node port when type is NodePort. |
| web.service.loadBalancerIP | string | `""` | Request a specific load balancer IP (deprecated in Kubernetes; prefer your load balancer's annotation). |
| web.service.loadBalancerSourceRanges | list | `[]` | Only accept connections from these CIDRs. |
| web.service.externalTrafficPolicy | string | `""` | External traffic policy. |
| web.service.annotations | object | `{}` | Service annotations. |
| web.ingress.enabled | bool | `false` | Create an Ingress for the web UI. |
| web.ingress.className | string | `""` | IngressClass name. |
| web.ingress.annotations | object | `{}` | Ingress annotations. |
| web.ingress.hosts | list | `[{"host":"sdrangel.home.arpa","paths":[{"path":"/","pathType":"Prefix"}]}]` | Ingress hosts. Each entry is `{host, paths}` or a plain hostname; `paths` defaults to `/` (Prefix). |
| web.ingress.tls | list | `[]` | TLS configuration. |

### Network policy and tests

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| networkPolicy.enabled | bool | `false` | Create NetworkPolicies for sdrangelsrv and the web gateway. |
| networkPolicy.apiFrom | list | `[]` | Extra peers allowed to reach the REST API. The web gateway is always allowed. |
| networkPolicy.mcpFrom | list | `[]` | Peers allowed to reach the MCP server, e.g. your LAN. Empty denies everything except the pod itself, which suits `kubectl port-forward`. |
| networkPolicy.remoteTcpFrom | list | `[]` | Peers allowed to reach the Remote TCP sink. Empty allows everyone; set your LAN, because the protocol has no authentication. |
| networkPolicy.webFrom | list | `[]` | Peers allowed to reach the web gateway. Empty allows everyone (it is password protected). |
| tests.image | object | `{"repository":"busybox","tag":"1.37"}` | Image for the test pod (needs `wget`). |

## License

SDRangel, SDRangelCli and the upstream container images are by Edouard Griffiths (F4EXB) and contributors, licensed under [GPL-3.0](https://github.com/f4exb/sdrangel/blob/master/LICENSE). This chart deploys those unmodified images. The only change is the one-line API URL patch to SDRangelCli's built JavaScript, applied at runtime inside your cluster.
