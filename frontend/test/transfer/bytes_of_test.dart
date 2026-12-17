import 'package:flutter_test/flutter_test.dart';
import 'package:pai_mobile/transfer/transfer_tracker.dart';

/// "180 of 820 MB": the short form a phone transfer row uses (board PhoneTransfers).
void main() {
  test('both sizes in the whole one\'s unit, whole numbers from 10 up', () {
    expect(bytesOf(180 * 1048576, 820 * 1048576), '180 of 820 MB');
    expect(bytesOf(232154726, 859832320), '221 of 820 MB');
  });

  test('one decimal below 10, without a trailing .0', () {
    expect(bytesOf(0.9 * 1073741824, 1.4 * 1073741824), '0.9 of 1.4 GB');
    expect(bytesOf(0, 2 * 1073741824), '0 of 2 GB');
  });

  test('bytes stay bytes', () {
    expect(bytesOf(12, 900), '12 of 900 B');
  });
}
