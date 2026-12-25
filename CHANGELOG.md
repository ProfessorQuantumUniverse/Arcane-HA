# Changelog

Versions follow [semantic versioning](https://semver.org/). Every version is a git tag
and a published GitHub release, and that release is what HACS installs. The version in
`custom_components/arcane/manifest.json` is the one being released; the release workflow
refuses a tag that disagrees with it or with this file.

## Unreleased

### Added

- Remote agents say how they are connected: since when, their latency and the connection
  type, and when Arcane last saw them (disabled by default). Arcane 2 only tells the first
  three for edge agents. All of it comes with the list of environments, so it takes no
  extra request or permission.

### Changed

- The device of a remote environment is now called an agent, and shows the version of the
  agent instead of the version of the Arcane instance. So does its **Arcane version**
  sensor.

## 0.7.0 (2026-12-25)

### Added

- CPU, memory and memory used sensors for every container, off by default under
  **Configure > Polling**. Arcane measures its containers when their list is sorted by
  what they use, so this takes no extra request and no socket per container. The API key
  needs `containers:read` on top of `containers:list`; without it the containers keep
  working and the missing permission is reported.
- A CA certificate of your own
  ([#14](https://github.com/ProfessorQuantumUniverse/Arcane-HA/issues/14)). Paste it when
  adding or reconfiguring the integration, and a self-signed certificate no longer needs
  verification to be turned off. A certificate that is not trusted is now named as the
  reason a connection fails.
- **Configure > Entities** can remove the devices of containers and projects that are gone
  from Arcane ([#13](https://github.com/ProfessorQuantumUniverse/Arcane-HA/issues/13)), off
  by default. They have to be gone for an hour while Arcane answers, and the containers of
  a stopped project are kept.

### Changed

- Arcane is asked for less. Image, volume and network counts, the Docker version and the
  version of remote environments are fetched every 5 minutes, and right after an action,
  instead of on every update. Entities are only written when something changed.
- A single failed call no longer makes entities unavailable. The last answer is kept for
  one update, and only a second failure in a row shows.
- The container and project counts of an environment that does not answer read unknown
  instead of 0.
- When Arcane cannot measure the containers, that is retried after 5 minutes rather than
  on every update.

### Fixed

- The entities of a container come back when its device was deleted while it was gone. That
  used to take a reload.
- A reply from Arcane that stalls halfway through is handled like any other timeout. It
  used to fail the whole update instead of only the part that was being read, and a
  button or switch showed a bare error instead of a message.
- The warning about disabled certificate verification no longer shows up for `http://`
  addresses, which have no certificate to verify
  ([#14](https://github.com/ProfessorQuantumUniverse/Arcane-HA/issues/14)).

## 0.6.1 (2026-11-24)

### Fixed

- Home Assistant 2026.8 and newer no longer warn that the integration links devices with
  the deprecated `via_device` parameter
  ([#12](https://github.com/ProfessorQuantumUniverse/Arcane-HA/issues/12)), which would
  have stopped working in 2027.8. Devices are now linked by `via_device_id`, and the
  environment and project devices are registered before anything that hangs below them.
  Older Home Assistant versions keep linking the way they did.

### Changed

- Release notes for container updates no longer depend on Arcane alone. When Arcane 3
  finds none, which is the case for a new image of `latest` that names no version, and
  always on Arcane 2, the integration reads the releases of the GitHub repository the
  image labels name itself. An update that skips versions now shows every release since
  the installed one, and a new image of a moving tag shows the newest release that tag
  follows. A failed lookup, for example while GitHub's limit for anonymous requests is
  used up, is tried again the next time the dialog opens.
- The README is reworked: Arcane is in the HACS default store now, and the page gained
  diagrams of how the integration works, the devices it creates and where release notes
  come from.

## 0.6.0 (2026-11-15)

### Added

- Support for Arcane 3.0
  ([#11](https://github.com/ProfessorQuantumUniverse/Arcane-HA/issues/11)). Arcane 3.0
  moved its whole REST API: `/api/app-version` became `/api/app/version`, every route
  under `/api/environments/{id}` moved to `/api/agents/{id}`, and starting, stopping or
  deploying is now an `action` parameter instead of a path of its own. The integration
  finds out which of the two an instance speaks from its version endpoint and keeps
  working with Arcane 2 as well. It checks again on every poll, so upgrading Arcane from
  Home Assistant does not break the integration on the way.
- Setup tells you when no Arcane API answers at the address, instead of reporting an
  unexpected error.
- Release notes for container updates. On Arcane 3 the update dialog shows the GitHub
  release notes of the version the update installs, which Arcane finds from the image
  labels. They are only fetched when the dialog asks for them and are kept per target
  version. Every container update also links to its release, or to the releases page of
  the repository the image names in its `org.opencontainers.image.source` label, which
  works on Arcane 2 as well.

### Changed

- Installing a container update now runs Arcane's own updater, the same as the update
  action in the Arcane UI, instead of a redeploy
  ([#10](https://github.com/ProfessorQuantumUniverse/Arcane-HA/issues/10)). A redeploy
  only pulls the tag the container already runs, so an image pinned to a version such as
  `1.2.3` never moved on. Arcane's updater applies what it found: a new digest of a
  moving tag, or, for a container with a version based update policy, the newer tag,
  which it also writes into the compose file. An update Arcane could not apply is now
  reported as an error with Arcane's reason.
- **API key permissions:** installing a container update needs `image-updates:apply` on
  Arcane 3 (`image-updates:check` on Arcane 2) instead of `containers:redeploy`. Only the
  redeploy buttons still need `containers:redeploy`. A key without the new permission
  gets a repair naming it the first time an install is refused. The release notes need
  `image-updates:read` on Arcane 3; without it the dialog just shows none.

## 0.5.2 (2026-10-10)

### Fixed

- Container updates now show up under *Settings > Updates*
  ([#8](https://github.com/ProfessorQuantumUniverse/Arcane-HA/issues/8)). An image on a
  moving tag such as `latest` is updated by a new digest under the same tag, so Arcane
  reported the tag as both the installed and the newest version, and Home Assistant read
  that as "up to date" even though the *Update available* sensor was on. Such an update
  is now shown with the short digests as its versions.
- Whether an update entity is on now follows Arcane's own verdict, the same one the
  *Update available* sensors show, instead of Home Assistant comparing the two versions.
  Digests cannot be put in order, and one made of digits only could read as older than
  the image already running.
- A new build of the Arcane version already running, as the `next` channel ships them,
  is listed as an update instead of being hidden behind two equal version numbers.
- The update title of an image on a registry with a port, such as
  `registry.local:5000/app`, is no longer cut off at the port, and an image pinned to a
  digest no longer shows part of that digest as its tag.

## 0.5.1 (2026-09-19)

### Fixed

- The icon at the top of the README is linked absolutely, so it also shows up where the
  README is rendered outside GitHub, HACS included.
- Publishing a release that someone had already written by hand failed the whole release
  run. An existing release is now left alone, notes and all.

### Changed

- The workflows check out and set up Python with the action versions that run on
  Node 24, which clears the deprecation warning on every run.

## 0.5.0 (2026-09-19)

First tagged release.

### Added

- **API key permissions** page under *Configure*. It lists the Arcane permissions the
  options in use need, split into monitoring and control, so a role can be built before
  anything runs into a 403. Options that are off are not listed.
- A repair under *Settings > System > Repairs* whenever Arcane refuses a call, listing
  every permission the API key was turned down for. It clears again once the key carries
  them. The same list is on the permissions page and in the diagnostics download.
- An action Arcane refuses now names the permission it needed instead of reporting a
  bare 403.

### Changed

- The integration now carries Arcane's own logo instead of a stand-in, in both the
  Home Assistant integration list and HACS. The `@2x` variants ship with the integration
  as well, so the icon stays sharp on a high resolution screen.
- Tagging a version publishes it. The release workflow checks the tag against the
  manifest and the changelog, runs the tests and writes the release notes from this
  file, and HACS no longer offers the default branch as something to install.
- The README says the same things in fewer words.

## 0.4.0 (2026-09-17)

### Added

- Update entity per environment for the Arcane instance itself, with the installed and
  newest version, the release notes and a link to the release page. Installing asks
  Arcane to pull its own newer image and restart, which needs the `system:upgrade`
  permission.
- Container update entities carry the image reference as their title.

Both kinds appear under **Settings > Updates** once they have an update.

### Fixed

- An Arcane instance that tracks a digest rather than a release reports an update without
  naming a version. The short digest now stands in as the newer version, so the entity no
  longer reads as up to date while an update is waiting.

## 0.3.0 (2026-09-13)

### Added

- Healthy binary sensor per container, for containers that define a health check, and an
  unhealthy container count per environment.
- Host CPU, memory and disk usage per environment, off by default.
- Arcane version as a diagnostic sensor.
- Redeploy button per container and per project, off by default.
- Prune button per environment for unused images, networks and build cache, off by
  default. Containers and volumes are never pruned.
- `arcane_container_state_changed`, `arcane_container_health_changed` and
  `arcane_project_state_changed` on the event bus, with `crashed` and `oom_killed`
  derived from the exit code.
- Device names carry their kind, so a container and a project of the same name no longer
  collide into `_2` suffixed entity IDs. Existing entity IDs are left untouched.
- Containers of a Compose project are nested under that project device.
- The options flow is split into Polling, Entities and Control.
- Brand assets ship inside the integration so HACS validates before the Home Assistant
  brands submission is accepted.

### Fixed

- Deploying a project was reported as failed even when it worked. Arcane answers `up` and
  `redeploy` with a newline delimited log stream rather than a JSON envelope, which the
  client rejected as invalid JSON.

### Security

- The WebSocket handshake followed redirects and replayed the API key header while doing
  so. A socket reached through a redirect is now rejected.
- The log stream is read in capped chunks and split by hand, so a reply without newlines
  cannot grow the buffer without bound.
- Reconfigure no longer fills the stored API key into the form. An empty field keeps the
  key that is already stored.

## 0.2.0 (2026-09-12)

### Added

- Options flow for the poll interval, which environments to follow, whether containers,
  projects and resource counts are polled at all, whether image update entities are
  created, and a read only mode. Switching a part off also stops the API calls behind it.
- Update entity per container that redeploys it onto the newer image.
- Options to include internal and hidden containers.
- Logo and brand assets.

### Fixed

- Replies were read with a single read, which returns only the first chunk, so a
  container list larger than one chunk failed to parse.

### Security

- Redirects are no longer followed, so the API key cannot be replayed against the host a
  redirect points at.
- Every dynamic path segment is percent escaped and the URL is passed through as encoded.
- Only http and https addresses are accepted; addresses carrying credentials, a query or
  a fragment are refused.
- A missing permission no longer triggers a re-authentication loop: only HTTP 401 asks
  for a new key, HTTP 403 leaves that part of the data empty.
- Container and project actions are checked against an allow list, API keys are rejected
  when empty or when they carry header separators, replies are size capped, and error
  bodies are truncated and stripped of control characters.

## 0.1.0 (2026-09-12)

### Added

- First version. Config flow with URL, API key and SSL verification, plus reauth and
  reconfigure.
- A device per environment, container and Compose project, with containers and projects
  added and removed while Home Assistant runs.
- Sensors for container, project, image, volume and network counts, image storage,
  container state and project status.
- Binary sensors for environment connectivity, running state and available image updates.
- Switches to start and stop containers and to bring projects up and down, and restart
  buttons for both.
- Diagnostics, English and German translations, HACS metadata and CI.
