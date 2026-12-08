import Flutter
import StoreKit
import UIKit

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    registerStoreReview(engineBridge.pluginRegistry)
  }

  /// `isAvailable` / `request` on `traxjourney/store_review` (issue #714): the
  /// system review prompt. iOS decides whether a sheet is shown at all and
  /// does not say, so `request` replies once it has asked.
  private func registerStoreReview(_ registry: FlutterPluginRegistry) {
    guard let registrar = registry.registrar(forPlugin: "StoreReview") else { return }
    let channel = FlutterMethodChannel(
      name: "traxjourney/store_review", binaryMessenger: registrar.messenger())
    channel.setMethodCallHandler { call, result in
      switch call.method {
      case "isAvailable":
        result(true)
      case "request":
        DispatchQueue.main.async {
          let scene = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .first { $0.activationState == .foregroundActive }
          guard let scene = scene else {
            result(FlutterError(code: "no_scene", message: "No active scene", details: nil))
            return
          }
          // requestReview(in:) needs iOS 14; the deployment target is 15.
          SKStoreReviewController.requestReview(in: scene)
          result(nil)
        }
      default:
        result(FlutterMethodNotImplemented)
      }
    }
  }
}
