/// What the backend says a device is doing right now (`DeviceStatus` on the server).
///
/// The wire value is the lower-case status string. An unknown or missing value maps to [unknown] instead of throwing,
/// so a newer backend with an extra state never breaks the device list.
enum DeviceState {
  online('online', 'Online'),
  offline('offline', 'Offline'),
  connecting('connecting', 'Connecting'),
  error('error', 'Error'),
  unknown('unknown', 'Unknown');

  const DeviceState(this.wire, this.label);

  /// The value in the backend's `status` field.
  final String wire;

  /// Plain-language name for the status pill.
  final String label;

  /// Reads a backend status string; anything not recognised is [unknown].
  static DeviceState fromWire(String? value) {
    final key = value?.trim().toLowerCase();
    for (final state in values) {
      if (state.wire == key) return state;
    }
    return unknown;
  }
}
