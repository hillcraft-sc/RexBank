import Testing
import CryptoKit
import Foundation

/// The 6-digit authenticator code for a base32 secret (RFC 6238: SHA-1, 30 seconds), as a phone's authenticator app makes it.
enum TOTP {
    static func code(secret: String, at date: Date = Date()) -> String {
        let key = SymmetricKey(data: base32(secret))
        var step = UInt64(date.timeIntervalSince1970 / 30).bigEndian
        let mac = Array(HMAC<Insecure.SHA1>.authenticationCode(for: Data(bytes: &step, count: 8), using: key))
        let o = Int(mac[19] & 0x0F)
        let n = (UInt32(mac[o] & 0x7F) << 24) | (UInt32(mac[o + 1]) << 16) | (UInt32(mac[o + 2]) << 8) | UInt32(mac[o + 3])
        return String(format: "%06d", n % 1_000_000)
    }

    static func base32(_ text: String) -> Data {
        let alphabet = Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
        var bits = 0, value = 0
        var out = Data()
        for ch in text.uppercased() where ch != "=" && ch != " " {
            guard let i = alphabet.firstIndex(of: ch) else { continue }
            value = (value << 5) | i; bits += 5
            if bits >= 8 { out.append(UInt8((value >> (bits - 8)) & 0xFF)); bits -= 8 }
        }
        return out
    }
}

@Test func totpMatchesTheStandardTestVector() {
    // RFC 6238 appendix B: the secret "12345678901234567890" at Unix time 59 gives 94287082 (8 digits), so 287082 in 6.
    let secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  // gitleaks:allow (the public RFC 6238 test secret)
    #expect(TOTP.code(secret: secret, at: Date(timeIntervalSince1970: 59)) == "287082")
    #expect(TOTP.code(secret: secret, at: Date(timeIntervalSince1970: 1111111109)) == "081804")
}
