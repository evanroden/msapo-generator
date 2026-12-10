# Azure signed-in memory pilot

The default remains anonymous browser memory. On an Azure Container App whose
main HTTP ingress requires Microsoft Entra sign-in, `EPC_AZURE_SSO_MEMORY=1`
and `EPC_AZURE_TENANT_ID=<tenant UUID>` switch the existing memory and Monthly
working-journal scope to a stable hash of the authenticated tenant and object
IDs. Display names and email addresses may change and are not storage keys.
The flag must never be enabled on a server where clients can inject the
`X-MS-CLIENT-PRINCIPAL` header. Invalid, missing, conflicting or foreign-tenant
claims stop the app instead of reverting to a shared browser cookie. An
identity change within an existing Streamlit session also stops the session.

This scopes convenience memory; it does not add authorization for shared
contracts, snapshots, source files, or other existing shared storage. Older
browser-scoped records are not automatically copied because the browser may
have been shared. They remain unchanged and require an explicit reviewed
migration if desired. Render and Azure have separate storage roots.

Before enabling: use an isolated Azure deployment and synthetic data; verify
the actual protected Streamlit WebSocket request supplies the expected Entra
tenant and object claims, and that forged external identity headers are not
accepted. Test two users on the same browser, the same user on two browsers,
sign out/in, refresh, account switching, unavailable claims, Monthly journal
conflicts and restart recovery. Confirm contract-level authorization separately.
Do not log tokens, raw claims or personal identifiers. The current tests use
synthetic headers, not a hosted authentication acceptance.
