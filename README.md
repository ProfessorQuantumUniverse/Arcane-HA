<p align="center">
  <img src="docs/images/banner.svg" alt="Arcane for Home Assistant" width="100%">
</p>

<p align="center">
  <a href="https://hacs.xyz"><img src="https://img.shields.io/badge/HACS-Default-41BDF5.svg?logo=homeassistantcommunitystore&logoColor=white" alt="HACS Default"></a>
  <a href="https://github.com/ProfessorQuantumUniverse/Arcane-HA/releases"><img src="https://img.shields.io/github/v/release/ProfessorQuantumUniverse/Arcane-HA?display_name=tag&sort=semver&color=6d28d9" alt="Release"></a>
  <a href="https://github.com/ProfessorQuantumUniverse/Arcane-HA/actions/workflows/validate.yml"><img src="https://github.com/ProfessorQuantumUniverse/Arcane-HA/actions/workflows/validate.yml/badge.svg" alt="Validate"></a>
  <a href="https://github.com/ProfessorQuantumUniverse/Arcane-HA/actions/workflows/tests.yml"><img src="https://github.com/ProfessorQuantumUniverse/Arcane-HA/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/ProfessorQuantumUniverse/Arcane-HA" alt="License"></a>
</p>

<!-- INSTALL BUTTONS START -->
<p align="center">
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=arcane"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Open your Home Assistant instance and start setting up Arcane" height="48"></a>
</p>
<!-- INSTALL BUTTONS END -->

<p align="center">
  <a href="#install">Install</a> |
  <a href="#set-up">Set up</a> |
  <a href="#devices-and-entities">Entities</a> |
  <a href="#updates">Updates</a> |
  <a href="#events">Events</a> |
  <a href="#how-it-is-built">How it is built</a> |
  <a href="CHANGELOG.md">Changelog</a>
</p>

Watch and control your Docker containers and Compose projects from Home Assistant,
through [Arcane](https://github.com/getarcaneapp/arcane), the modern Docker management
UI.

- **Devices** for every Arcane environment, Compose project and container, nested the
  way your stacks are.
- **Control**: switches to start and stop, buttons to restart and redeploy, and pruning
  of unused images.
- **Updates** under **Settings > Updates**, installed through Arcane's own updater, with
  the release notes of what you are about to install.
- **Automations** on crashes, out of memory kills, health changes and project state.
- **Arcane 2 and 3**, local and remote environments, found out on their own.

<table>
  <tr>
    <td width="50%"><img src="docs/images/screenshot-project.webp" alt="A Compose project in Home Assistant with its switch, restart and redeploy buttons, sensors and the container below it"></td>
    <td width="50%"><img src="docs/images/screenshot-container.webp" alt="A container in Home Assistant with its switch, restart and redeploy buttons, state and image update"></td>
  </tr>
  <tr>
    <td align="center">A Compose project</td>
    <td align="center">A container</td>
  </tr>
</table>

The screenshots are from a German Home Assistant. The integration speaks English and German.

## How it works

<p align="center">
  <img src="docs/images/how-it-works.svg" alt="Home Assistant polls Arcane and sends actions to it, Arcane manages the Docker hosts, release notes come from GitHub" width="100%">
</p>

The integration talks to Arcane only, never to Docker directly. It polls Arcane's REST
API with an API key, every 30 seconds by default, and sends actions the same way.
Arcane does the work on the host, also on remote agents, so everything Arcane manages
shows up in Home Assistant.

## Install

You need Home Assistant 2025.2 or newer, an Arcane 2 or Arcane 3 instance it can reach,
and an Arcane API key.

**HACS (recommended).** Arcane is in the HACS default store. Open HACS, search for
**Arcane**, download it and restart Home Assistant.

**By hand.** Copy `custom_components/arcane` from the
[latest release](https://github.com/ProfessorQuantumUniverse/Arcane-HA/releases/latest)
into your `config/custom_components/` and restart.

## Set up

1. In Arcane, create an API key under **Settings > API keys**.
2. In Home Assistant, go to **Settings > Devices & services > Add integration** and pick
   **Arcane**, or use the **Add integration** button above.
3. Enter the address of your instance, for example `http://192.168.1.10:3552`, and the
   key.

Use the address Arcane is actually served on. Redirects are deliberately not followed, so
the API key is never handed to another host. If setup complains about a redirect, use the
address it points at. Whether the instance speaks the Arcane 2 or the Arcane 3 API is
found out on its own, also after you upgrade Arcane.

### API key permissions

The integration works out what your setup needs and tells you: open it and choose
**Configure > API key permissions**. Copy that list into the role behind the key under
**Settings > Roles** in Arcane. Turning an option off drops its permissions from the
list.

Only `environments:list` is required. A key without the rest still sets up; the parts it
cannot reach stay empty and actions fail with an error naming the permission. Whenever
Arcane refuses a call, the permission lands in a repair under
**Settings > System > Repairs**, so a key that is too narrow says so.

<details>
<summary>Every permission and what it is for</summary>

| For | Permissions |
| --- | --- |
| Monitoring | `environments:list`, `containers:list`, `projects:list`, `images:list`, `volumes:list`, `networks:list`, `system:read` |
| Control | `containers:start`, `containers:stop`, `containers:restart`, `projects:deploy`, `projects:down`, `projects:restart` |
| Container CPU and memory | `containers:read` |
| Installing container updates | `image-updates:apply` on Arcane 3, `image-updates:check` on Arcane 2 |
| Release notes from Arcane | `image-updates:read`, Arcane 3 only |
| Redeploy buttons | `containers:redeploy` |
| Prune button | `system:prune` |
| Upgrading Arcane itself | `system:upgrade` |

</details>

## Devices and entities

<p align="center">
  <img src="docs/images/devices.svg" alt="An environment device with a Compose project below it, the containers of the project below that, and a standalone container directly below the environment" width="100%">
</p>

Containers appear as child devices of their Compose project. New containers and projects
are added while Home Assistant keeps running. The entities of one that is gone from Arcane
turn unavailable. You can delete its device from the device page, or let the integration do
it: see **Remove devices that are gone from Arcane** below.

### Environment

<details>
<summary>Screenshot of an environment</summary>
<p align="center">
  <img src="docs/images/screenshot-environment.webp" alt="An environment in Home Assistant with counts of containers, projects, images, volumes and networks, and the load of the host" width="70%">
</p>
</details>

| Entity | Type | Notes |
| --- | --- | --- |
| Online | binary sensor | Whether Arcane reaches the environment |
| Containers, running, stopped | sensor | Live counts |
| Container updates available | sensor | Containers with a newer image |
| Unhealthy containers | sensor | Failing health checks |
| Projects, Projects running | sensor | |
| Images, Unused images, Image storage | sensor | |
| Volumes, Unused volumes, Networks | sensor | |
| Arcane | update | Upgrades the Arcane instance itself |
| Host CPU, memory, disk | sensor | Off by default |
| Docker version, Arcane version | sensor | Diagnostic, disabled by default. Of the agent in a remote environment |
| Last seen | sensor | Remote agents only, disabled by default |
| Connected since, Latency, Connection type | sensor | Remote agents only. On Arcane 2 only edge agents |
| Prune unused | button | Off by default |

### Container

| Entity | Type | Notes |
| --- | --- | --- |
| *(container name)* | switch | Starts and stops it |
| Image update | update | Installs through Arcane's updater |
| Running, Update available | binary sensor | |
| Healthy | binary sensor | Only with a health check defined |
| State, Status | sensor | `running`, `exited`, `paused` and so on |
| Image, Created | sensor | Diagnostic |
| CPU, Memory, Memory used | sensor | Off by default |
| Restart | button | |
| Redeploy | button | Off by default |

### Compose project

| Entity | Type | Notes |
| --- | --- | --- |
| *(project name)* | switch | On runs `up`, off runs `down` |
| Running, Update available | binary sensor | |
| Status | sensor | `running`, `partially running`, `stopped` and so on |
| Services, Services running | sensor | |
| Restart | button | |
| Redeploy | button | Off by default |

## Options

Open the integration and choose **Configure**.

**Polling:** how often Arcane is polled (30 s by default, 10 to 3600), which
environments to follow, and whether containers, Compose projects, resource counts, host
statistics and the CPU and memory of every container are polled at all. Internal and
hidden containers are skipped unless you ask for them. Switching a part off also stops
the API calls behind it, which keeps a big host manageable.

**Entities:** update entities, health sensors, device name prefixes, nesting containers
under their project, firing events, and removing devices that are gone from Arcane. That
last one is off by default. It deletes a container or project once Arcane has answered
without it for an hour; an outage never deletes anything, and the containers of a stopped
project are kept.

**Control:** whether Home Assistant may control anything at all, plus the redeploy and
prune buttons, which are off by default.

### Device names

A container and a project often share a name, and Home Assistant builds entity IDs from
the device name, so the second one would only get `_2` suffixed IDs. With the prefix on,
you get `Container kopia` and `Project kopia`, so `switch.container_kopia` and
`switch.project_kopia`. Existing entity IDs are never rewritten, so an upgrade keeps
whatever it already has.

## Updates

<p align="center">
  <img src="docs/images/screenshot-updates.webp" alt="Two container updates in the updates panel of Home Assistant" width="75%">
</p>

Container updates and the Arcane instance itself both show up under
**Settings > Updates**, next to core and add-on updates. Installing a container update
runs Arcane's own updater, the same as the update action in the Arcane UI. Installing
the Arcane update asks Arcane to pull its own newer image and restart, so everything
here goes unavailable for a moment.

An entity only appears in that panel while it has an update and can install it, so with
control turned off the entities still report versions but stay out of the way.

### Images pinned to a version

What counts as an update is Arcane's call. By default Arcane watches the tag a container
runs for a new digest, which is how `latest` and other moving tags are updated. For an
image pinned to a version such as `1.2.3`, tell Arcane to follow versions with a label on
the service:

```yaml
services:
  app:
    image: example/app:1.2.3
    labels:
      com.getarcaneapp.arcane.updater.strategy: tag
      # Optional: stay within one major version.
      com.getarcaneapp.arcane.updater.constraint: 1.x
```

Arcane then reports `1.3.0` as the update, and installing it writes the new tag into the
compose file and recreates the container on it.

### Release notes

<p align="center">
  <img src="docs/images/release-notes.svg" alt="Opening an update asks Arcane 3 for the release notes first and GitHub second, and shows every release since the installed version" width="100%">
</p>

The update dialog of a container shows the release notes of what it installs. They are
only fetched when you open the dialog, and kept for that version.

1. **Arcane 3** is asked first. It looks the release up on GitHub from the
   `org.opencontainers.image.source` label of the image, with the GitHub token set in
   Arcane if there is one.
2. When Arcane has nothing, which happens for a new image of `latest` that names no
   version, and always on Arcane 2, the integration reads the releases of that
   repository itself.
3. An update that skips versions shows every release in between, from the installed
   version up. A new image of a moving tag gets the newest release the tag follows:
   `latest` or `stable` the newest stable release, `2` or `1.4` the newest one of that
   line. The dialog says when the notes are matched that way.

Images that name no GitHub repository in their labels, such as official Docker Hub
images like `nginx`, have no release notes. GitHub allows 60 anonymous requests per
hour, which is plenty for opening update dialogs. Every container update also links to
its release, or to the releases page of the repository.

## Events

With events on, these fire on the bus and work as automation triggers:

| Event | Data |
| --- | --- |
| `arcane_container_state_changed` | `container`, `state`, `previous_state`, `exit_code`, `crashed`, `oom_killed`, `environment`, `environment_id` |
| `arcane_container_health_changed` | `container`, `health`, `previous_health`, `environment`, `environment_id` |
| `arcane_project_state_changed` | `project`, `project_id`, `status`, `previous_status`, `environment`, `environment_id` |

`crashed` means a running container stopped with a non zero exit code, and `oom_killed`
narrows that to exit code 137, the fingerprint of an out of memory kill. Nothing fires
for the first update after a restart or for a container that has just appeared.

```yaml
automation:
  - triggers:
      - trigger: event
        event_type: arcane_container_state_changed
        event_data:
          crashed: true
    actions:
      - action: notify.mobile_app
        data:
          message: "{{ trigger.event.data.container }} crashed with exit code {{ trigger.event.data.exit_code }}"
```

## Good to know

**Pruning** removes unused images, unused networks and the build cache. Containers and
volumes are never touched, because both hold state you cannot pull back. The option picks
how far it goes: no button at all, dangling images only, or every unused image. A button
in Home Assistant has no confirmation dialog, so leave it off unless you want one press
to act immediately.

**Host statistics** are off by default. Arcane only offers them over a WebSocket and
sends the current sample right after the handshake, so the integration opens a socket,
takes one sample per update and closes it again.

**Container CPU and memory** are off by default as well, because Docker has to measure
every running container on each update. They come with the container list, so there is no
extra request. CPU is a share of the whole host: a container that keeps one of four
cores busy reads 25%. Memory is a share of the container's limit, or of the host's memory
if it has none. A container that is not running is not measured and reads unknown.

**Security.** The API key travels in the `X-Api-Key` header, never in a URL, and is
redacted from diagnostics. Only `http://` and `https://` addresses are accepted, and
addresses carrying credentials are rejected because they end up in log lines. Redirects
are not followed. For a self-signed certificate or a CA of your own, paste the certificate
into **CA certificate** when adding or reconfiguring the integration; only what it vouches
for is trusted then. Certificate verification can be switched off as a last resort, but
then anyone on the way can read the API key, and Home Assistant warns at startup. Plain
HTTP is not encrypted at all, so keep it to a network you control. The only other host the
integration talks to is `api.github.com`, without credentials, for release notes.

**Behaviour.** Every selected environment is polled, remote agents included; one that is
unreachable reports as offline instead of failing the whole update. Containers, projects
and host statistics are read on every update; the image, volume and network counts and the
versions change rarely and are read every 5 minutes, and after every action. A call that
fails once keeps its last answer for one update.

Container entities are keyed by name, so they survive a redeploy that changes the
container ID. Stopping a project runs `down`, which removes its containers, so those
entities are unavailable until it is deployed again. A health sensor is added when the
container reports a health check at the moment it is discovered; one that gains a check
later picks it up after a reload.

## How it is built

The architecture came first. Before there was any code, I spent a long time on how Arcane
works and how an integration should sit on top of it, and worked from Arcane's own source
code rather than from assumptions about its API. The choices that shape the project:

- **Arcane is the only way in.** Home Assistant never gets access to the Docker socket,
  only an API key that can be as narrow as you like.
- **Nothing you cannot pull back is pruned.** Containers and volumes are left alone, and
  the more drastic buttons are off until you turn them on.
- **What you switch off is not polled**, so a big host stays manageable.

I use AI coding agents for much of the implementation. What gets built, how it fits
together and what ends up in a release is my decision, and so is fixing it when something
breaks. Every pull request and every change on `main` runs the test suite against Home
Assistant's own test harness on two Python versions, plus linting and the hassfest and
HACS validation.

If something in the code looks wrong to you, please
[open an issue](https://github.com/ProfessorQuantumUniverse/Arcane-HA/issues). Pull
requests are welcome too.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

Home Assistant's test harness needs Linux or macOS; on Windows, run the tests in WSL or
a `python:3.13` or `python:3.14` container. CI runs both, as Home Assistant 2026.3 and
newer need Python 3.14.

### Releasing

The version lives in `custom_components/arcane/manifest.json` and HACS reads it from
there. A release is that version, tagged:

1. Bump `version` in the manifest and add the matching `## X.Y.Z` section to
   `CHANGELOG.md`.
2. Run `python scripts/release.py check vX.Y.Z` to confirm the three agree.
3. Merge, then push the tag. The release workflow rechecks, runs the tests and publishes
   the GitHub release with that changelog section as its notes.

HACS installs the newest published release, so a tag that was never released stays
invisible.

## Star History

<a href="https://www.star-history.com/?repos=professorquantumuniverse%2Farcane-ha&type=date&logscale=&releases=&legend=bottom-right">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=professorquantumuniverse/arcane-ha&type=date&theme=dark&legend=bottom-right" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=professorquantumuniverse/arcane-ha&type=date&legend=bottom-right" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=professorquantumuniverse/arcane-ha&type=date&legend=bottom-right" />
 </picture>
</a>

---

<p align="center">
  <a href="https://ko-fi.com/professorquantumuniverse"><img src="https://ko-fi.com/img/githubbutton_sm.svg" alt="Support me on Ko-fi" height="30"></a>
</p>
