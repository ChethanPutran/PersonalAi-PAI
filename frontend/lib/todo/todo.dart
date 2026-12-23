/// The part of the open list an item is shown in.
enum TodoBucket {
  overdue('Overdue'),
  today('Today'),
  later('Later'),
  undated('No date');

  const TodoBucket(this.label);
  final String label;
}

/// When an item is due: a day, or a day with a time. The server sends it in the user's own time zone, so the digits are
/// shown as they come and never converted.
class TodoDue {
  const TodoDue(this.day, {this.time});

  /// The day at midnight.
  final DateTime day;

  /// "17:00", or null when only a day was given.
  final String? time;

  static final _shape = RegExp(r'^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}:\d{2}))?');

  static TodoDue? tryParse(Object? raw) {
    final m = raw is String ? _shape.firstMatch(raw) : null;
    if (m == null) return null;
    return TodoDue(DateTime(int.parse(m[1]!), int.parse(m[2]!), int.parse(m[3]!)), time: m[4]);
  }

  static String _two(int n) => n.toString().padLeft(2, '0');

  /// "2026-12-24" or "2026-12-24T17:00": what the server reads as the user's local time.
  String get wire => '${day.year}-${_two(day.month)}-${_two(day.day)}${time == null ? '' : 'T$time'}';

  static const _months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  /// "Today 17:00", "Tomorrow", "24 Dec", "3 Jan 2027".
  String label(DateTime now) {
    final days = DateTime.utc(
      day.year,
      day.month,
      day.day,
    ).difference(DateTime.utc(now.year, now.month, now.day)).inDays;
    final date = switch (days) {
      0 => 'Today',
      1 => 'Tomorrow',
      -1 => 'Yesterday',
      _ => '${day.day} ${_months[day.month - 1]}${day.year == now.year ? '' : ' ${day.year}'}',
    };
    return time == null ? date : '$date $time';
  }
}

/// Something the user has to do.
class Todo {
  const Todo({
    required this.id,
    required this.title,
    this.note = '',
    this.list = '',
    this.due,
    this.overdue = false,
    this.remind = false,
    this.done = false,
  });

  final String id;
  final String title;
  final String note;
  final String list;
  final TodoDue? due;
  final bool overdue;

  /// A reminder is waiting to go off.
  final bool remind;
  final bool done;

  TodoBucket bucket(DateTime now) {
    if (overdue) return TodoBucket.overdue;
    final day = due?.day;
    if (day == null) return TodoBucket.undated;
    return day == DateTime(now.year, now.month, now.day) ? TodoBucket.today : TodoBucket.later;
  }

  /// A row without an id or a title is dropped.
  static Todo? tryParse(Object? raw) {
    if (raw is! Map || raw['id'] is! String || raw['title'] is! String) return null;
    String text(Object? v) => v is String ? v : '';
    return Todo(
      id: raw['id'] as String,
      title: raw['title'] as String,
      note: text(raw['note']),
      list: text(raw['list']),
      due: TodoDue.tryParse(raw['due']),
      overdue: raw['overdue'] == true,
      remind: raw['remind'] == true,
      done: raw['done'] == true,
    );
  }
}

/// What the To-do screen shows: the items asked for and the names of the user's lists.
class TodoPage {
  const TodoPage({this.items = const [], this.lists = const []});
  final List<Todo> items;
  final List<String> lists;
}

/// The fields of the editor, for a new item or an existing one.
class TodoDraft {
  const TodoDraft({required this.title, this.note = '', this.list = '', this.due, this.remind = false});
  final String title;
  final String note;
  final String list;
  final TodoDue? due;
  final bool remind;

  Map<String, Object?> toJson() => {
    'title': title.trim(),
    'note': note.trim(),
    if (list.trim().isNotEmpty) 'list': list.trim(),
    'due': due?.wire,
    'remind': remind,
  };
}
