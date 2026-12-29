"""Run virtax-meter inside a virtax machine of its own.

Sketch against the documented Python SDK (docs.virtax.dev): make a boot
disk from a Python OCI image, start a small machine from it, install the
meter inside and leave it collecting. Not yet run on a live cluster —
see README "Status". Needs VIRTAX_API / VIRTAX_API_KEY set; the meter
machine needs its own key with read access (vx key create).
"""
import os

import virtax  # pip install virtax


def main() -> None:
    client = virtax.Client()
    disk = client.image.oci("python:3.12-slim")
    machine = client.machine.create(
        name="ops--virtax-meter", disk=disk, cpus=1, memory=1 * virtax.GiB,
        wait=True)
    print("meter machine:", machine)
    # In a real deployment, ship this repo into the machine (client.fs),
    # then: pip install virtax && python3 -m virtax_meter collect --watch
    # with VIRTAX_API pointing back at the cluster ingress, and expose the
    # dashboard with client.port.allocate(machine, 8787).
    assert os.environ.get("VIRTAX_API"), "set VIRTAX_API first"


if __name__ == "__main__":
    main()
