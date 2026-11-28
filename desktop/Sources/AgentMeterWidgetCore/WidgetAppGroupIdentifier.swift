import Foundation

public enum WidgetAppGroupIdentifier {
    public static let production = "group.com.prabhavalabs.agentmeter.shared"

    public static func resolve(plistValue: String?) -> String {
        guard let plistValue else { return production }
        let value = plistValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard value.isEmpty == false, value.contains("$(") == false else {
            return production
        }
        return value
    }
}
