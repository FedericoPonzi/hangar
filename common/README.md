# Shared host utilities

## Docker Engine on Ubuntu

Both runtime implementations use Docker to build their images. If Docker is not
already installed, this optional helper installs Docker Engine from Docker's
official Ubuntu repository:

```bash
# From the repository root, as your normal user:
./common/install-docker-ubuntu.sh
```

The script uses `sudo` to remove conflicting Docker packages, configure the
package repository, install Docker, start its service, and add your user to the
`docker` group. That group grants privileged access to the host through Docker.
It also runs a `hello-world` container. Review the script before running it.

It starts Docker now but does not explicitly enable it at boot. Group membership
changes require a new login or `newgrp docker`. For other operating systems,
install Docker using the appropriate platform instructions.

After setup, follow the [Docker](../v1-docker/README.md) or
[Firecracker](../v2-vmm/README.md) README. This installer is never invoked
automatically by either wrapper.
