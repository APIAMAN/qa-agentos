/** What the API accepts for targets and credentials (execution_contracts/request.py). */
export const METHODS = ["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"] as const;
export const SAFE_METHODS: readonly string[] = ["GET", "HEAD", "OPTIONS"];

export interface SecretField {
  name: string;
  label: string;
  /** Shown while typing; everything else is masked. */
  visible?: boolean;
}

export const CREDENTIAL_KINDS: Record<string, { label: string; fields: SecretField[] }> = {
  api_key: { label: "API key", fields: [{ name: "value", label: "Key" }] },
  bearer: { label: "Bearer token", fields: [{ name: "token", label: "Token" }] },
  basic: {
    label: "User and password",
    fields: [
      { name: "username", label: "User", visible: true },
      { name: "password", label: "Password" },
    ],
  },
  oauth2_client: {
    label: "OAuth client",
    fields: [
      { name: "client_id", label: "Client ID", visible: true },
      { name: "client_secret", label: "Client secret" },
    ],
  },
};

export const credentialKindLabel = (kind: string) => CREDENTIAL_KINDS[kind]?.label ?? kind;
