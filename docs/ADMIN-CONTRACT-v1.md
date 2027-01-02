# Auth → Control Center → Billing administrative contract v1

Only Auth issues administrative RS256/JWKS tokens. Control Center is identified
by `client_id=control-center` and `act.sub=svc:control-center`; the human
operator is the numeric `sub`/`operator_id`. Billing requires the exact
audience `billing`, configured issuer, `token_kind=admin`, an Owner or Finance
role, `webauthn` in `amr`, and `acr=urn:pac:admin:webauthn`.

Every sensitive token carries `grant_id`, `operation`, `resource`, and a
lowercase SHA-256 `params_sha256`. Billing locks the matching durable grant,
checks operator, token `jti`, capability, expiry, revocation, exact binding and
one-use counter before changing financial state. Role/session/grant revocation
therefore blocks already issued tokens. No legacy claim names, HS256 fallback,
service-principal-as-operator or scope-only fallback is accepted.
