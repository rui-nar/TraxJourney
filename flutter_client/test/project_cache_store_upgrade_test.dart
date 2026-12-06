// The on-device trip cache keyed rows by owner and trip name until issue
// #681, and by `<uid>:<trip_id>` since. An old row can never be found by id,
// so the store's version 2 drops the table and recreates it (D3).
//
// No sqflite engine runs under `flutter test`, so this stands in for the
// plugin's method channel — as sqflite's own tests do — with just enough of a
// database behind it: the version pragma, the table, and its rows. The open
// itself is sqflite's: it reads the version, picks onCreate or onUpgrade, and
// writes the new version.

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite/sqflite.dart';

import 'package:traxjourney_client/src/projects/project_cache_store_native.dart';

const _channel = MethodChannel('com.tekartik.sqflite');

/// The database behind the channel.
class _FakeDb {
  _FakeDb({this.userVersion = 0, this.hasTable = false, List<String>? keys})
      : keys = keys ?? [];

  int userVersion;
  bool hasTable;

  /// The `cache_key` of each row in the table.
  final List<String> keys;

  /// Every statement run outside the version pragma and transactions.
  final statements = <String>[];

  Future<Object?> handle(MethodCall call) async {
    final args = (call.arguments as Map?)?.cast<String, Object?>() ?? {};
    final sql = (args['sql'] as String? ?? '').trim();
    switch (call.method) {
      case 'getDatabasesPath':
        return '/fake';
      case 'openDatabase':
        return 1;
      case 'closeDatabase':
        return null;
      case 'query':
        if (sql == 'PRAGMA user_version') {
          return {
            'columns': ['user_version'],
            'rows': [
              [userVersion],
            ],
          };
        }
        if (!hasTable) {
          throw PlatformException(code: 'sqlite_error', message: 'no such table');
        }
        final wanted = (args['arguments'] as List?)?.first;
        return {
          'columns': [
            'lock_version',
            'schema_version',
            'meta_gz',
            'low_res_geo_gz',
            'full_details_gz',
            'updated_at',
          ],
          'rows': [
            for (final k in keys)
              if (k == wanted) [1, 2, null, null, null, 0],
          ],
        };
      case 'execute':
        final version = RegExp(r'^PRAGMA user_version = (\d+)$').firstMatch(sql);
        if (version != null) {
          userVersion = int.parse(version.group(1)!);
          return null;
        }
        if (sql.startsWith('BEGIN') || sql == 'COMMIT' || sql == 'ROLLBACK') {
          return null;
        }
        statements.add(sql.split('(').first.trim());
        if (sql.startsWith('DROP TABLE IF EXISTS project_cache')) {
          hasTable = false;
          keys.clear();
        } else if (sql.startsWith('CREATE TABLE project_cache')) {
          if (hasTable) {
            throw PlatformException(
                code: 'sqlite_error', message: 'table already exists');
          }
          hasTable = true;
        }
        return null;
    }
    return null;
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  // What the plugin's registration does on a device; no plugin registers
  // under `flutter test`.
  databaseFactory = databaseFactorySqflitePlugin;

  late _FakeDb db;

  void install(_FakeDb fake) {
    db = fake;
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_channel, db.handle);
  }

  setUp(cacheStoreResetForTest);
  tearDown(() async {
    await cacheStoreResetForTest();
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(_channel, null);
  });

  test('a version 1 database opens empty at version 2', () async {
    install(_FakeDb(userVersion: 1, hasTable: true, keys: ['1:7:Japan']));

    await cacheStoreInit();

    expect(db.userVersion, 2);
    expect(db.statements,
        ['DROP TABLE IF EXISTS project_cache', 'CREATE TABLE project_cache']);
    expect(db.hasTable, isTrue);
    expect(db.keys, isEmpty);
    expect(await cacheStoreRead('1:7:Japan'), isNull);
  });

  test('a new database is created at version 2', () async {
    install(_FakeDb());

    await cacheStoreInit();

    expect(db.userVersion, 2);
    expect(db.statements, ['CREATE TABLE project_cache']);
  });

  test('a version 2 database keeps its rows', () async {
    install(_FakeDb(userVersion: 2, hasTable: true, keys: ['1:t1']));

    await cacheStoreInit();

    expect(db.statements, isEmpty);
    expect(await cacheStoreRead('1:t1'), isNotNull);
  });
}
