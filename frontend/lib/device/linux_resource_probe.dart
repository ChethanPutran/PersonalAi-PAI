// lib/device/linux_resource_probe.dart
//
// The Linux desktop's own figures (CPU, memory, disk, network, battery, NVIDIA GPUs, this app's use), read from
// /proc and /sys. Same shape as the Android `pai/resources` channel, so `ResourceReporter` treats both alike. A figure
// that cannot be read is null, never 0. Only totals: no process, file or network names leave the device.
import 'dart:io';

/// Runs a short command and returns its output, or null when it is missing, fails or takes too long.
typedef CommandRunner = Future<String?> Function(String program, List<String> arguments);

class LinuxResourceProbe {
  LinuxResourceProbe({this.root = '', CommandRunner? run, DateTime Function()? clock, String? home})
    : _run = run ?? _runCommand,
      _clock = clock ?? DateTime.now,
      _home = home ?? Platform.environment['HOME'] ?? '/';

  /// Prefix of every path read (tests point it at a folder of samples).
  final String root;
  final CommandRunner _run;
  final DateTime Function() _clock;
  final String _home;

  /// `/proc/<pid>/stat` counts in ticks of 1/100 s on every Linux the app runs on (USER_HZ).
  static const int _ticksPerSecond = 100;
  static const Duration _commandLimit = Duration(seconds: 3);
  static const Duration _gpuRetryAfter = Duration(minutes: 10);

  ({int busy, int total})? _lastCpu;
  ({DateTime at, int rx, int tx})? _lastNet;
  ({DateTime at, int ticks})? _lastOwn;
  DateTime? _gpuRetryAt;

  Future<Map<String, dynamic>> sample() async {
    final memory = await _memory();
    final load = (await _read('/proc/loadavg'))?.split(' ').first;
    return {
      'cpu': {
        'percent': await _cpuPercent(),
        'load1': load == null ? null : double.tryParse(load),
        'cores': Platform.numberOfProcessors,
      },
      'memory': memory,
      'disk': await _disk(),
      'gpus': await _gpus(),
      'network': await _network(),
      'battery': await _battery(),
      'pai': await _own(),
    };
  }

  Future<Map<String, dynamic>> profile() async {
    final cpuinfo = await _read('/proc/cpuinfo') ?? '';
    final model = RegExp(r'^model name\s*:\s*(.+)$', multiLine: true).firstMatch(cpuinfo)?.group(1);
    final release = await _read('/etc/os-release') ?? '';
    final os = RegExp(r'^PRETTY_NAME="?([^"\n]+)"?$', multiLine: true).firstMatch(release)?.group(1);
    return {
      'cpu_model': model?.trim(),
      'cores': Platform.numberOfProcessors,
      'ram_total': (await _memory())?['total'],
      'disk_total': (await _disk())?['total'],
      'gpus': [
        for (final g in await _gpus()) {'name': g['name'], 'mem_total': g['mem_total']},
      ],
      'has_battery': await _battery() != null,
      'os': os ?? 'Linux',
    };
  }

  /// Busy share of all cores since the last sample; null the first time.
  Future<double?> _cpuPercent() async {
    final line = (await _read('/proc/stat'))?.split('\n').first;
    if (line == null || !line.startsWith('cpu ')) return null;
    final f = line.trim().split(RegExp(r'\s+')).skip(1).map((x) => int.tryParse(x) ?? 0).toList();
    if (f.length < 8) return null;
    // user nice system idle iowait irq softirq steal (guest time is already inside user)
    final total = f.take(8).reduce((a, b) => a + b);
    final now = (busy: total - f[3] - f[4], total: total);
    final last = _lastCpu;
    _lastCpu = now;
    if (last == null || now.total <= last.total) return null;
    return (100.0 * (now.busy - last.busy) / (now.total - last.total)).clamp(0.0, 100.0);
  }

  Future<Map<String, dynamic>?> _memory() async {
    final text = await _read('/proc/meminfo');
    if (text == null) return null;
    final total = _kib(text, 'MemTotal'), available = _kib(text, 'MemAvailable');
    return total == null || available == null ? null : {'total': total, 'available': available};
  }

  Future<Map<String, dynamic>?> _disk() async {
    final out = await _run('df', ['-B1', '--output=size,avail', _home]);
    final f = out?.trim().split('\n').last.trim().split(RegExp(r'\s+')).map(int.tryParse).toList();
    if (f == null || f.length != 2 || f[0] == null || f[1] == null) return null;
    return {'total': f[0], 'free': f[1]};
  }

  /// The interface that carries the default route: adding every interface up would count VPN and container traffic twice.
  Future<Map<String, dynamic>> _network() async {
    String? name;
    var best = 1 << 62;
    for (final line in (await _read('/proc/net/route') ?? '').split('\n').skip(1)) {
      final f = line.trim().split(RegExp(r'\s+'));
      if (f.length < 8 || f[1] != '00000000' || f[7] != '00000000') continue;
      final metric = int.tryParse(f[6]) ?? 0;
      if (metric < best) (name, best) = (f[0], metric);
    }
    // No IPv4 default route can still mean IPv6: say unknown, not "no network".
    if (name == null) return {'kind': 'unknown', 'metered': null, 'rx_bps': null, 'tx_bps': null};
    final dir = '/sys/class/net/$name';
    final wifi = await Directory('$root$dir/wireless').exists();
    final wired = await FileSystemEntity.type('$root$dir/device') != FileSystemEntityType.notFound;
    final rx = int.tryParse((await _read('$dir/statistics/rx_bytes'))?.trim() ?? '');
    final tx = int.tryParse((await _read('$dir/statistics/tx_bytes'))?.trim() ?? '');
    double? down, up;
    if (rx != null && tx != null) {
      final now = (at: _clock(), rx: rx, tx: tx);
      final last = _lastNet;
      _lastNet = now;
      final seconds = last == null ? 0.0 : now.at.difference(last.at).inMilliseconds / 1000;
      // Counters that went down belong to another interface or a reset: no rate this time.
      if (last != null && seconds > 0 && rx >= last.rx && tx >= last.tx) {
        down = (rx - last.rx) / seconds;
        up = (tx - last.tx) / seconds;
      }
    }
    final kind = wifi
        ? 'wifi'
        : wired
        ? 'ethernet'
        : 'other';
    return {'kind': kind, 'metered': null, 'rx_bps': down, 'tx_bps': up};
  }

  /// The machine's battery, or null on a desktop. A mouse or headset battery (scope Device) does not count.
  Future<Map<String, dynamic>?> _battery() async {
    const base = '/sys/class/power_supply';
    try {
      await for (final entry in Directory('$root$base').list()) {
        final dir = '$base/${entry.uri.pathSegments.lastWhere((s) => s.isNotEmpty)}';
        if ((await _read('$dir/type'))?.trim() != 'Battery') continue;
        if ((await _read('$dir/scope'))?.trim() == 'Device') continue;
        final percent = double.tryParse((await _read('$dir/capacity'))?.trim() ?? '');
        if (percent == null) continue;
        final status = (await _read('$dir/status'))?.trim();
        return {
          'percent': percent.clamp(0.0, 100.0),
          'charging': status == null || status == 'Unknown' ? null : status != 'Discharging',
          'power_save': null,
        };
      }
    } on FileSystemException {
      return null;
    }
    return null;
  }

  Future<List<Map<String, dynamic>>> _gpus() async {
    final retryAt = _gpuRetryAt;
    if (retryAt != null && _clock().isBefore(retryAt)) return const [];
    final out = await _run('nvidia-smi', [
      '--query-gpu=name,utilization.gpu,memory.total,memory.used',
      '--format=csv,noheader,nounits',
    ]);
    if (out == null) {
      _gpuRetryAt = _clock().add(_gpuRetryAfter); // no NVIDIA card, or the driver hiccuped: do not ask every beat
      return const [];
    }
    int? mib(String s) => switch (int.tryParse(s)) {
      final v? => v * 1024 * 1024,
      null => null,
    };
    return [
      for (final f in out.trim().split('\n').map((l) => l.split(',').map((x) => x.trim()).toList()))
        if (f.length == 4) {'name': f[0], 'util': double.tryParse(f[1]), 'mem_total': mib(f[2]), 'mem_used': mib(f[3])},
    ];
  }

  /// This app's own share of all cores, and its memory.
  Future<Map<String, dynamic>> _own() async {
    final stat = await _read('/proc/self/stat');
    // The program name (2nd field) may hold spaces: count the fields after its closing bracket.
    final f = stat?.substring(stat.lastIndexOf(')') + 1).trim().split(' ');
    double? cpu;
    if (f != null && f.length > 12) {
      final now = (at: _clock(), ticks: (int.tryParse(f[11]) ?? 0) + (int.tryParse(f[12]) ?? 0));
      final last = _lastOwn;
      _lastOwn = now;
      final seconds = last == null ? 0.0 : now.at.difference(last.at).inMilliseconds / 1000;
      if (last != null && seconds > 0) {
        final used = (now.ticks - last.ticks) / _ticksPerSecond;
        cpu = (100.0 * used / seconds / Platform.numberOfProcessors).clamp(0.0, 100.0);
      }
    }
    return {'cpu_percent': cpu, 'rss': _kib(await _read('/proc/self/status') ?? '', 'VmRSS')};
  }

  static int? _kib(String text, String key) {
    final m = RegExp('^$key:\\s+(\\d+) kB', multiLine: true).firstMatch(text);
    return m == null ? null : int.parse(m.group(1)!) * 1024;
  }

  Future<String?> _read(String path) async {
    try {
      return await File('$root$path').readAsString();
    } on FileSystemException {
      return null;
    }
  }

  static Future<String?> _runCommand(String program, List<String> arguments) async {
    try {
      final process = await Process.start(program, arguments, environment: {'LC_ALL': 'C'});
      final output = process.stdout.transform(const SystemEncoding().decoder).join();
      process.stderr.drain<void>().ignore();
      final code = await process.exitCode.timeout(
        _commandLimit,
        onTimeout: () {
          process.kill(ProcessSignal.sigkill);
          return -1;
        },
      );
      return code == 0 ? await output : null;
    } on ProcessException {
      return null; // not installed
    }
  }
}
