/// The session token stays inside `ApiClient` (issue #703).
///
/// A request that carries our token any way other than through an `ApiClient`
/// method skips the session-ended check, so the device does not sign out when
/// another device resets the password. This scans `lib/` and fails, naming
/// the file and line, when code outside `lib/src/api/` builds a Bearer header,
/// reads the raw token, or makes a request of its own.
///
/// A source scan cannot tell our API from an external host, so raw `http` use
/// is allow-listed explicitly, each entry with its reason. An entry is keyed
/// on the file plus the matched line's text, not a line number, so an
/// unrelated edit above it does not break the test.
library;

import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// A file allowed to match, and the text its matching line must contain.
typedef _Allowed = ({String file, String text, String reason});

/// Files that may read the token or build authorization headers.
const _tokenReaders = <String, String>{
  'auth/auth_notifier.dart': 'reads the JWT expiry claim',
  'projects/projects_notifier.dart':
      'the streaming upload, which cannot go through ApiClient.send',
};

/// Raw `http.get(` / `http.post(` / `http.Client(` / `.send()` uses.
const _rawHttp = <_Allowed>[
  (
    file: 'projects/sync_import_notifier.dart',
    text: 'http.get(Uri.parse(photoUrl))',
    reason: 'fetches an external photo host; no token is sent',
  ),
  (
    file: 'shared/shared_project_screen.dart',
    text: 'http.get(Uri.parse(url))',
    reason: 'SharedProjectNotifier.photoBytes: share links need no session',
  ),
  (
    file: 'projects/upload/trip_file_io.dart',
    text: 'request.send()',
    reason: 'the streaming uploader; ProjectsNotifier runs the session check',
  ),
];

final _bearer = RegExp(r'Bearer ');
final _tokenRead = RegExp(r'rawSessionToken|\.authorization\(');
final _rawRequest = RegExp(r'\bhttp\.(get|post|Client)\(|\.send\(\)');

void main() {
  /// `lib/`-relative path with forward slashes, or null for files under
  /// `lib/src/api/` (where the token legitimately lives).
  String? scanned(File file) {
    final path = file.path.replaceAll('\\', '/');
    if (!path.endsWith('.dart')) return null;
    final rel = path.substring(path.indexOf('lib/src/') + 'lib/src/'.length);
    return rel.startsWith('api/') ? null : rel;
  }

  test('no code outside lib/src/api/ sends our token on its own', () {
    final offenders = <String>[];
    final usedAllowances = <_Allowed>{};
    for (final entity in Directory('lib').listSync(recursive: true)) {
      if (entity is! File) continue;
      final rel = scanned(entity);
      if (rel == null) continue;
      final lines = entity.readAsLinesSync();
      for (var i = 0; i < lines.length; i++) {
        final line = lines[i];
        final where = 'lib/src/$rel:${i + 1}: ${line.trim()}';
        if (_bearer.hasMatch(line)) {
          offenders.add('$where  [builds a Bearer header]');
        }
        if (_tokenRead.hasMatch(line) && !_tokenReaders.containsKey(rel)) {
          offenders.add('$where  [reads the session token]');
        }
        if (_rawRequest.hasMatch(line)) {
          final allowed = _rawHttp
              .where((a) => a.file == rel && line.contains(a.text))
              .toList();
          if (allowed.isEmpty) {
            offenders.add('$where  [makes its own http request]');
          }
          usedAllowances.addAll(allowed);
        }
      }
    }
    expect(offenders, isEmpty,
        reason: 'Send through ApiClient (send, getRaw, postRaw, photoImage) '
            'so a session-ended 401 signs the device out. If the request '
            'goes to an external host or needs no session, add it to '
            '_rawHttp in test/api/token_stays_in_api_client_test.dart '
            'with the reason.');
    // A stale allow-list entry would silently permit a future bypass.
    final stale = _rawHttp.where((a) => !usedAllowances.contains(a)).toList();
    expect(stale, isEmpty,
        reason: 'These allow-list entries match no line any more; remove '
            'them: $stale');
  });
}
