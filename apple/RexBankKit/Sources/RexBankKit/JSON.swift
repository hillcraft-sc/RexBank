import Foundation

/// Any JSON value. The screens read the server's answers through this, so a field the server adds never breaks the
/// app and a screen can use whatever the web page uses without a typed model for every answer.
public enum JSON: Sendable, Equatable, Hashable {
    case null
    case bool(Bool)
    case number(Double)
    case string(String)
    case array([JSON])
    case object([String: JSON])

    public init(_ data: Data) throws {
        self = try JSONDecoder().decode(JSON.self, from: data)
    }

    /// From plain Swift values (dictionaries, arrays, strings, numbers, booleans, nil). Anything else becomes null.
    public init(any value: Any?) {
        switch value {
        case nil, is NSNull: self = .null
        case let v as JSON: self = v
        case let v as Bool: self = .bool(v)
        case let v as Int: self = .number(Double(v))
        case let v as Double: self = .number(v)
        case let v as String: self = .string(v)
        case let v as [Any?]: self = .array(v.map(JSON.init(any:)))
        case let v as [String: Any?]: self = .object(v.mapValues(JSON.init(any:)))
        default: self = .null
        }
    }

    /// Reading a missing key gives null; setting one on an object adds it (on anything else it makes an object).
    public subscript(key: String) -> JSON {
        get {
            if case .object(let o) = self { return o[key] ?? .null }
            return .null
        }
        set {
            var o = object
            o[key] = newValue
            self = .object(o)
        }
    }

    public subscript(index: Int) -> JSON {
        if case .array(let a) = self, a.indices.contains(index) { return a[index] }
        return .null
    }

    public var isNull: Bool { self == .null }
    public var string: String? {
        switch self { case .string(let s): s; case .number(let n): n == n.rounded() ? String(Int(n)) : String(n); default: nil }
    }
    public var str: String { string ?? "" }
    public var double: Double? {
        switch self { case .number(let n): n; case .string(let s): Double(s); case .bool(let b): b ? 1 : 0; default: nil }
    }
    public var num: Double { double ?? 0 }
    public var int: Int? { double.map { Int($0.rounded()) } }
    public var bool: Bool? { if case .bool(let b) = self { return b }; return double.map { $0 != 0 } }
    public var truthy: Bool {
        switch self {
        case .null: false
        case .bool(let b): b
        case .number(let n): n != 0
        case .string(let s): !s.isEmpty
        case .array, .object: true
        }
    }
    public var array: [JSON] { if case .array(let a) = self { return a }; return [] }
    public var object: [String: JSON] { if case .object(let o) = self { return o }; return [:] }
    /// The object's keys in a stable order (JSON objects have none; the server's order is lost on decoding).
    public var keys: [String] { object.keys.sorted() }

    public var data: Data { (try? JSONEncoder().encode(self)) ?? Data("null".utf8) }
}

extension JSON: Codable {
    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let b = try? c.decode(Bool.self) { self = .bool(b) }
        else if let n = try? c.decode(Double.self) { self = .number(n) }
        else if let s = try? c.decode(String.self) { self = .string(s) }
        else if let a = try? c.decode([JSON].self) { self = .array(a) }
        else { self = .object(try c.decode([String: JSON].self)) }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .null: try c.encodeNil()
        case .bool(let b): try c.encode(b)
        case .number(let n): if n == n.rounded(), abs(n) < 1e15 { try c.encode(Int64(n)) } else { try c.encode(n) }
        case .string(let s): try c.encode(s)
        case .array(let a): try c.encode(a)
        case .object(let o): try c.encode(o)
        }
    }
}

extension JSON: ExpressibleByStringLiteral, ExpressibleByIntegerLiteral, ExpressibleByFloatLiteral, ExpressibleByBooleanLiteral,
                ExpressibleByArrayLiteral, ExpressibleByDictionaryLiteral, ExpressibleByNilLiteral {
    public init(stringLiteral value: String) { self = .string(value) }
    public init(integerLiteral value: Int) { self = .number(Double(value)) }
    public init(floatLiteral value: Double) { self = .number(value) }
    public init(booleanLiteral value: Bool) { self = .bool(value) }
    public init(arrayLiteral elements: JSON...) { self = .array(elements) }
    public init(dictionaryLiteral elements: (String, JSON)...) { self = .object(Dictionary(elements, uniquingKeysWith: { $1 })) }
    public init(nilLiteral: ()) { self = .null }
}

public extension JSON {
    static func of(_ s: String?) -> JSON { s.map(JSON.string) ?? .null }
    static func of(_ n: Double?) -> JSON { n.map(JSON.number) ?? .null }
    static func of(_ n: Int?) -> JSON { n.map { .number(Double($0)) } ?? .null }
}
