import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/models/device.dart';
import 'package:pai_mobile/ui/transfers/transfers_screen.dart';

DeviceInfo device(String platform, String type) => DeviceInfo(
  id: 'd',
  name: 'd',
  appVersion: '1',
  runtimeVersion: '1',
  platform: platform,
  osVersion: '1',
  architecture: 'x86_64',
  deviceType: type,
  status: 'online',
  capabilities: const [],
  metadata: const {},
);

void main() {
  test('each kind of device asks for its own Files plugin settings', () {
    expect(filesPluginIdFor(device('android', 'phone')), 'files_android');
    expect(filesPluginIdFor(device('linux', 'server')), 'files_server');
    expect(filesPluginIdFor(device('linux', 'desktop')), 'files');
    expect(filesPluginIdFor(device('linux', 'laptop')), 'files');
    expect(filesPluginIdFor(device('android', 'server')), 'files_android'); // the platform wins on a phone
  });
}
