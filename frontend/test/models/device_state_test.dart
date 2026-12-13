import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/models/device_state.dart';

DeviceInfo _device(String status, {bool connected = false}) =>
    DeviceInfo.fromJson({'id': 'd1', 'name': 'Laptop', 'status': status, 'connected': connected});

void main() {
  test('every backend status maps to its state, in any case', () {
    expect(DeviceState.fromWire('online'), DeviceState.online);
    expect(DeviceState.fromWire('OFFLINE'), DeviceState.offline);
    expect(DeviceState.fromWire('connecting'), DeviceState.connecting);
    expect(DeviceState.fromWire('error'), DeviceState.error);
  });

  test('a missing or new status is unknown instead of an exception', () {
    expect(DeviceState.fromWire(null), DeviceState.unknown);
    expect(DeviceState.fromWire('hibernating'), DeviceState.unknown);
  });

  test('connecting and error are kept as the backend reported them', () {
    expect(_device('connecting').state, DeviceState.connecting);
    expect(_device('error').state, DeviceState.error);
  });

  test('a live presence push beats a stale offline or unknown status, but never hides an error', () {
    expect(_device('offline', connected: true).state, DeviceState.online);
    expect(_device('unknown', connected: true).state, DeviceState.online);
    expect(_device('error', connected: true).state, DeviceState.error);
  });
}
