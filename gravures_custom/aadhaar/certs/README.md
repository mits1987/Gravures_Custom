# UIDAI production certificates

These are the public certificates UIDAI publishes for offline verification of
Aadhaar payloads ("Latest production public key certificate" on
https://uidai.gov.in - Developer Portal > Certificate Details).

They are kept here so the Secure QR signature can be checked **offline** - the
bench never calls UIDAI.

| file | valid from | valid to | SHA-256 fingerprint |
|---|---|---|---|
| `uidai_auth_prod_2025.cer` | 2025-08-14 | 2028-08-13 | `DD:BA:7A:C9:27:3E:E3:55:0B:7A:08:E2:FA:79:2F:95:23:7F:71:82:B1:EF:95:BC:4E:BA:B5:10:A2:F2:19:8C` |
| `uidai_auth_prod_2019.cer` | 2019-10-22 | 2022-10-21 | `A4:BB:95:0C:19:1C:E2:24:29:42:3F:38:27:55:52:6E:4D:57:0C:93:22:24:97:B5:CC:A6:45:D7:2B:CA:B9:2E` |
| `uidai_auth_prod_2016.cer` | 2016-12-30 | 2019-12-30 | `C2:68:AC:D0:A7:BC:B6:D2:80:A7:69:A7:97:8D:A2:13:8D:72:FC:62:00:A7:EB:24:9E:B8:5F:BB:81:42:2E:CF` |

## Refreshing

UIDAI rotates the production key every few years.  When a freshly printed
Aadhaar letter stops verifying:

1. download the current certificate from the UIDAI developer portal
   (`uidai_auth_prod.cer`, PEM format),
2. drop it in this folder as `uidai_auth_prod_<year>.cer`,
3. `bench --site <site> restart` (the certificates are read on every request,
   but the workers keep the old code in memory).

Verify what you downloaded before trusting it:

```bash
openssl x509 -in uidai_auth_prod_2025.cer -noout -subject -dates
openssl x509 -in uidai_auth_prod_2025.cer -noout -fingerprint -sha256
```

The subject must belong to UIDAI (`O = UIDAI`), and the fingerprint has to
match the one UIDAI publishes.

## Note on expiry

The signature is checked against the key that produced it, never against the
certificate's dates: an Aadhaar letter printed while the 2019 key was current
must still verify today, and the 2019 key is still in this folder for exactly
that reason.
