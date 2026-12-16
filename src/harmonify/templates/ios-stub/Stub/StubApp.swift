// harmonify's own small app, signed with the customer's free Apple team: built only to get a provisioning
// profile for a bundle ID (ios/signing.py), kept installed so the iPhone keeps trusting the team, and, under the
// original's bundle ID and keychain groups with -wipeKeychain, run once to clear what an earlier run left there.
import Security
import SwiftUI

@main
struct StubApp: App {
    @State private var said = "harmonify"

    var body: some Scene {
        WindowGroup {
            Text(said).onAppear {
                if ProcessInfo.processInfo.arguments.contains("-wipeKeychain") {
                    // no access group named: every group this app's signature holds; synced (iCloud Keychain)
                    // items too, which a query without kSecAttrSynchronizable leaves
                    let classes = [kSecClassGenericPassword, kSecClassInternetPassword, kSecClassKey,
                                   kSecClassCertificate, kSecClassIdentity]
                    let status = classes.map {
                        SecItemDelete([kSecClass as String: $0,
                                       kSecAttrSynchronizable as String: kSecAttrSynchronizableAny] as CFDictionary)
                    }
                    said = status.allSatisfy { $0 == errSecSuccess || $0 == errSecItemNotFound } ? "cleared" : "failed"
                    print("harmonify-wipe: \(said)")  // harmonify reads it through devicectl's --console
                    exit(said == "cleared" ? 0 : 1)
                }
            }
        }
    }
}
