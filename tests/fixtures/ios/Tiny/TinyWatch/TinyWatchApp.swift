import SwiftUI

@main
struct TinyWatchApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}

struct ContentView: View {
    var body: some View {
        NavigationStack {
            NavigationLink("Workout") { WorkoutView() }
        }
    }
}

struct WorkoutView: View {
    var body: some View { Button("Start") {} }
}
