import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/device/linux_resource_probe.dart';
import 'package:pai_mobile/device/resource_reporter.dart';

void main() {
  late Directory root;
  late DateTime now;
  late List<String> commands;

  void put(String path, String text) => File('${root.path}$path')
    ..createSync(recursive: true)
    ..writeAsStringSync(text);

  LinuxResourceProbe probe({String? gpus}) => LinuxResourceProbe(
    root: root.path,
    home: '/home/someone',
    clock: () => now,
    run: (program, arguments) async {
      commands.add(program);
      return program == 'df' ? '  1B-blocks  Avail\n 1000 250\n' : gpus;
    },
  );

  setUp(() {
    root = Directory.systemTemp.createTempSync('pai_probe');
    now = DateTime.utc(2026, 1, 2);
    commands = [];
    put('/proc/stat', 'cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 1 1 1\n');
    put('/proc/loadavg', '1.42 1.00 0.50 1/900 4242\n');
    put('/proc/meminfo', 'MemTotal:       1000 kB\nMemFree: 1 kB\nMemAvailable:    400 kB\n');
    put(
      '/proc/net/route',
      'Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n'
          'wlan0\t00000000\t0124180A\t0003\t0\t0\t600\t00000000\t0\t0\t0\n'
          'eth0\t00000000\t0124180A\t0003\t0\t0\t100\t00000000\t0\t0\t0\n'
          'docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n',
    );
    Directory('${root.path}/sys/class/net/eth0/device').createSync(recursive: true);
    put('/sys/class/net/eth0/statistics/rx_bytes', '1000\n');
    put('/sys/class/net/eth0/statistics/tx_bytes', '500\n');
    put('/proc/self/stat', '42 (pai (mobile) x) S 1 1 1 0 -1 0 0 0 0 0 100 50 0 0 20 0 1 0 5 0 0\n');
    put('/proc/self/status', 'Name:\tpai\nVmRSS:\t  2048 kB\n');
  });
  tearDown(() => root.deleteSync(recursive: true));

  test('totals come at once; a rate needs two samples and is null before that, never 0', () async {
    final p = probe();
    final first = await p.sample();
    expect(first['cpu'], {'percent': null, 'load1': 1.42, 'cores': Platform.numberOfProcessors});
    expect(first['memory'], {'total': 1000 * 1024, 'available': 400 * 1024});
    expect(first['disk'], {'total': 1000, 'free': 250});
    expect(first['network'], {'kind': 'ethernet', 'metered': null, 'rx_bps': null, 'tx_bps': null});
    expect(first['pai'], {'cpu_percent': null, 'rss': 2048 * 1024});

    now = now.add(const Duration(seconds: 10));
    put('/proc/stat', 'cpu  130 0 120 740 110 0 0 0 0 0\n'); // 50 busy of 100
    put('/sys/class/net/eth0/statistics/rx_bytes', '21000\n');
    put('/sys/class/net/eth0/statistics/tx_bytes', '1500\n');
    put('/proc/self/stat', '42 (pai (mobile) x) S 1 1 1 0 -1 0 0 0 0 0 150 100 0 0 20 0 1 0 5 0 0\n');
    final second = await p.sample();
    expect((second['cpu'] as Map)['percent'], 50.0);
    expect((second['network'] as Map)['rx_bps'], 2000.0);
    expect((second['network'] as Map)['tx_bps'], 100.0);
    expect((second['pai'] as Map)['cpu_percent'], closeTo(10 / Platform.numberOfProcessors, 1e-9)); // 1 s in 10 s
  });

  test('a counter that went down gives no rate', () async {
    final p = probe();
    await p.sample();
    now = now.add(const Duration(seconds: 10));
    put('/sys/class/net/eth0/statistics/rx_bytes', '5\n');
    expect(((await p.sample())['network'] as Map)['rx_bps'], isNull);
  });

  test("a laptop's battery is reported, a mouse's is not", () async {
    put('/sys/class/power_supply/mouse/type', 'Battery\n');
    put('/sys/class/power_supply/mouse/scope', 'Device\n');
    put('/sys/class/power_supply/mouse/capacity', '5\n');
    expect((await probe().sample())['battery'], isNull);
    expect((await probe().profile())['has_battery'], isFalse);
    put('/sys/class/power_supply/BAT0/type', 'Battery\n');
    put('/sys/class/power_supply/BAT0/capacity', '64\n');
    put('/sys/class/power_supply/BAT0/status', 'Discharging\n');
    expect((await probe().sample())['battery'], {'percent': 64.0, 'charging': false, 'power_save': null});
  });

  test('NVIDIA cards are reported; without the tool it is asked again only after 10 minutes', () async {
    expect((await probe(gpus: 'RTX 4000, 30, 1024, 512\n').sample())['gpus'], [
      {'name': 'RTX 4000', 'util': 30.0, 'mem_total': 1024 * 1024 * 1024, 'mem_used': 512 * 1024 * 1024},
    ]);
    commands.clear();
    final p = probe();
    await p.sample();
    await p.sample();
    expect(commands.where((c) => c == 'nvidia-smi').length, 1);
    now = now.add(const Duration(minutes: 11));
    await p.sample();
    expect(commands.where((c) => c == 'nvidia-smi').length, 2);
  });

  test('nothing readable gives unknown figures and never throws', () async {
    final s = await LinuxResourceProbe(root: '${root.path}/missing', run: (_, _) async => null).sample();
    expect((s['cpu'] as Map)['percent'], isNull);
    expect(s['memory'], isNull);
    expect(s['disk'], isNull);
    expect((s['network'] as Map)['kind'], 'unknown');
    expect(s['battery'], isNull);
  });

  test('the reporter sends the desktop figures, GPUs and the hardware line', () async {
    put('/proc/cpuinfo', 'processor : 0\nmodel name\t: Test CPU\n');
    put('/etc/os-release', 'NAME=x\nPRETTY_NAME="Ubuntu 24.04"\n');
    final r = ResourceReporter(linux: probe(gpus: 'RTX, 1, 2, 1\n'))..lastRttMs = 4;
    final fields = await r.heartbeatFields();
    final sample = fields['resources'] as Map;
    expect((sample['gpus'] as List).single['name'], 'RTX');
    expect((sample['network'] as Map)['rtt_ms'], 4);
    expect(sample.containsKey('battery'), isFalse);
    final profile = fields['profile'] as Map;
    expect((profile['cpu_model'], profile['os'], profile['has_battery']), ('Test CPU', 'Ubuntu 24.04', false));
  });

  test('this machine: two real samples', () async {
    final p = LinuxResourceProbe();
    await p.sample();
    await Future<void>.delayed(const Duration(milliseconds: 300));
    final s = await p.sample();
    expect((s['cpu'] as Map)['percent'], isNotNull);
    expect((s['memory'] as Map)['total'], greaterThan(0));
    expect((s['disk'] as Map)['total'], greaterThan(0));
  }, skip: Platform.isLinux ? false : 'Linux only');
}
