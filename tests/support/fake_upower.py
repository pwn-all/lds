"""A UPower display device on a private D-Bus bus, for Battery Status tests.

Run with the system Python (python3-dbus, python3-gi): `python3 fake_upower.py BUS_ADDRESS PERCENTAGE`. Owns
org.freedesktop.UPower on that bus and serves /org/freedesktop/UPower/devices/DisplayDevice: a discharging battery
at PERCENTAGE with an hour left, which is what Chromium's BatteryStatusManagerLinux reads. Prints "ready" once the
name is owned.
"""

import sys

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

DEVICE = "org.freedesktop.UPower.Device"


class DisplayDevice(dbus.service.Object):
    def __init__(self, bus: dbus.Bus, percentage: float) -> None:
        super().__init__(bus, "/org/freedesktop/UPower/devices/DisplayDevice")
        self.props = {
            "Type": dbus.UInt32(2),  # battery
            "IsPresent": dbus.Boolean(True),
            "State": dbus.UInt32(2),  # discharging
            "Percentage": dbus.Double(percentage),
            "TimeToEmpty": dbus.Int64(3600),
            "TimeToFull": dbus.Int64(0),
        }

    @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="ss", out_signature="v")
    def Get(self, interface: str, name: str) -> object:
        return self.props[name]

    @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface: str) -> dict:
        return self.props if interface == DEVICE else {}


def main() -> None:
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.bus.BusConnection(sys.argv[1])
    name = dbus.service.BusName("org.freedesktop.UPower", bus)
    device = DisplayDevice(bus, float(sys.argv[2]))
    print("ready", flush=True)
    GLib.MainLoop().run()
    del name, device


if __name__ == "__main__":
    main()
