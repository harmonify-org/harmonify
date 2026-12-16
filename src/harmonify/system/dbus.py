"""One bounded D-Bus method call (Linux), shared by keep-awake (logind) and desktop notifications. jeepney's own
timeouts bound every step: the connection's authentication and the reply."""

from __future__ import annotations


class Refused(Exception):
    """The service answered with a D-Bus error; `name` is its error name."""

    def __init__(self, name: str):
        super().__init__(name)
        self.name = name


def call(bus: str, destination: str, path: str, interface: str, member: str, signature: str = "",
         args: tuple = (), timeout: float = 5) -> tuple:
    """The reply's body. Refused for an error reply; OSError, KeyError (no bus address) or TimeoutError when the bus
    can't be reached or doesn't answer. File descriptors in the reply arrive as jeepney FileDescriptor objects, which
    the caller owns; the connection is closed before this returns."""
    # here, not at the top: the module imports on every OS (jeepney is a Linux-only dependency)
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.wrappers import DBusErrorResponse, unwrap_msg

    msg = new_method_call(DBusAddress(path, bus_name=destination, interface=interface), member, signature or None, args)
    with open_dbus_connection(bus=bus, enable_fds=True) as conn:
        reply = conn.send_and_get_reply(msg, timeout=timeout)
    try:
        return tuple(unwrap_msg(reply))
    except DBusErrorResponse as e:
        raise Refused(str(e.name)) from None
