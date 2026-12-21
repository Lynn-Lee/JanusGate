export class WebAuthnCancelled extends Error {
  constructor() {
    super('cancelled');
    this.name = 'WebAuthnCancelled';
  }
}

export class WebAuthnFailed extends Error {
  constructor() {
    super('failed');
    this.name = 'WebAuthnFailed';
  }
}

export type PublicKeyDescriptor = { id: string; type: string };

export type AssertionPayload = {
  credential_id: string;
  client_data_json: string;
  authenticator_data: string;
  signature: string;
};

export type RegistrationPayload = AssertionPayload & {
  public_key_spki: string;
};

type AssertionOptions = {
  userVerification?: UserVerificationRequirement;
  challenge: string;
  rpId: string;
  allowCredentials: PublicKeyDescriptor[];
  timeoutMs: number;
  signal?: AbortSignal;
};

type RegistrationOptions = {
  passkey?: boolean;
  challenge: string;
  rpId: string;
  rpName: string;
  userId: string;
  userName: string;
  userDisplayName: string;
  excludeCredentials: PublicKeyDescriptor[];
  timeoutMs: number;
  signal?: AbortSignal;
};

function bufferToB64url(value: ArrayBuffer): string {
  const bytes = new Uint8Array(value);
  let binary = '';
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

function b64urlToBuffer(value: string): ArrayBuffer {
  const padded = value.replace(/-/g, '+').replace(/_/g, '/');
  const binary = atob(padded + '='.repeat((4 - (padded.length % 4)) % 4));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes.buffer;
}

function isUserCancel(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'NotAllowedError';
}

export async function requestSecurityKeyAssertion(options: AssertionOptions): Promise<AssertionPayload> {
  if (!window.PublicKeyCredential || !navigator.credentials?.get) {
    throw new WebAuthnFailed();
  }
  let credential: Credential | null;
  try {
    credential = await navigator.credentials.get({
      publicKey: {
        challenge: b64urlToBuffer(options.challenge),
        rpId: options.rpId,
        allowCredentials: options.allowCredentials.map((item) => ({
          type: 'public-key',
          id: b64urlToBuffer(item.id)
        })),
        userVerification: options.userVerification ?? 'discouraged',
        timeout: options.timeoutMs
      },
      signal: options.signal
    });
  } catch (err) {
    if (isUserCancel(err)) {
      throw new WebAuthnCancelled();
    }
    throw new WebAuthnFailed();
  }
  if (!credential || credential.type !== 'public-key') {
    throw new WebAuthnFailed();
  }
  const assertion = credential as PublicKeyCredential;
  const response = assertion.response as AuthenticatorAssertionResponse;
  return {
    credential_id: bufferToB64url(assertion.rawId),
    client_data_json: bufferToB64url(response.clientDataJSON),
    authenticator_data: bufferToB64url(response.authenticatorData),
    signature: bufferToB64url(response.signature)
  };
}

export async function createSecurityKey(options: RegistrationOptions): Promise<RegistrationPayload> {
  if (!window.PublicKeyCredential || !navigator.credentials?.create) {
    throw new WebAuthnFailed();
  }
  let credential: Credential | null;
  try {
    credential = await navigator.credentials.create({
      publicKey: {
        challenge: b64urlToBuffer(options.challenge),
        rp: { id: options.rpId, name: options.rpName },
        user: {
          id: b64urlToBuffer(options.userId),
          name: options.userName,
          displayName: options.userDisplayName
        },
        pubKeyCredParams: [{ type: 'public-key', alg: -7 }],
        authenticatorSelection: options.passkey ? {
          residentKey: 'required', userVerification: 'required'
        } : {
          authenticatorAttachment: 'cross-platform',
          residentKey: 'discouraged',
          userVerification: 'discouraged'
        },
        attestation: 'none',
        excludeCredentials: options.excludeCredentials.map((item) => ({
          type: 'public-key',
          id: b64urlToBuffer(item.id)
        })),
        timeout: options.timeoutMs
      },
      signal: options.signal
    });
  } catch (err) {
    if (isUserCancel(err)) {
      throw new WebAuthnCancelled();
    }
    throw new WebAuthnFailed();
  }
  if (!credential || credential.type !== 'public-key') {
    throw new WebAuthnFailed();
  }
  const created = credential as PublicKeyCredential;
  const response = created.response as AuthenticatorAttestationResponse;
  const publicKey = response.getPublicKey();
  if (!publicKey) {
    throw new WebAuthnFailed();
  }
  return {
    credential_id: bufferToB64url(created.rawId),
    client_data_json: bufferToB64url(response.clientDataJSON),
    authenticator_data: bufferToB64url(response.getAuthenticatorData()),
    signature: '',
    public_key_spki: bufferToB64url(publicKey)
  };
}
