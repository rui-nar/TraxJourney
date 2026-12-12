/// Says, app-wide, that an import has just changed a trip (#730).
///
/// The import screen reloads the app-wide trip notifier itself, but a screen
/// with a notifier of its own — the view screen — is out of its reach, and
/// the import can end after the import screen has been left. Such a screen
/// listens here and reloads when [last] is the trip it holds.
///
/// Fired once per run that changed the trip, when the run ends; never for a
/// run that changed nothing, and never by merely closing the import screen.
library;

import 'package:flutter/foundation.dart';

import '../core/project_ref.dart';

class TripImportSignal extends ChangeNotifier {
  ProjectRef? _last;

  /// The trip the last finished import changed.
  ProjectRef? get last => _last;

  /// An import into [ref] has ended and changed it.
  void finished(ProjectRef ref) {
    _last = ref;
    notifyListeners();
  }
}

final tripImportSignal = TripImportSignal();
