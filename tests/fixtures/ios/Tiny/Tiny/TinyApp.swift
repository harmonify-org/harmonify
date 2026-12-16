import SwiftUI

@main
struct TinyApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}

struct ContentView: View {
    @State private var count = 0

    var body: some View {
        NavigationStack {
            VStack {
                Text("Tapped \(count) times")
                Button("Tap") { count += 1 }
                NavigationLink("About") { AboutView() }
            }
            .navigationTitle("Tiny")
        }
    }
}

struct AboutView: View {
    var body: some View { Text("A tiny app for harmonify's tests") }
}
