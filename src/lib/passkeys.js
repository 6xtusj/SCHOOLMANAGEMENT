import { base44 } from '@/api/base44Client';

function decodeBase64Url(value) {
  const base64 = value.replace(/-/g, '+').replace(/_/g, '/');
  const binary = atob(base64 + '='.repeat((4 - base64.length % 4) % 4));
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

function encodeBase64Url(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = '';
  bytes.forEach((value) => { binary += String.fromCharCode(value); });
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

function decodeCredentialOptions(options) {
  return {
    ...options,
    challenge: decodeBase64Url(options.challenge),
    ...(options.user ? { user: { ...options.user, id: decodeBase64Url(options.user.id) } } : {}),
    ...(options.excludeCredentials ? {
      excludeCredentials: options.excludeCredentials.map((credential) => ({
        ...credential,
        id: decodeBase64Url(credential.id),
      })),
    } : {}),
    ...(options.allowCredentials ? {
      allowCredentials: options.allowCredentials.map((credential) => ({
        ...credential,
        id: decodeBase64Url(credential.id),
      })),
    } : {}),
  };
}

function serializeCredential(credential) {
  const response = credential.response;
  const serializedResponse = {
    clientDataJSON: encodeBase64Url(response.clientDataJSON),
  };
  if (response.attestationObject) {
    serializedResponse.attestationObject = encodeBase64Url(response.attestationObject);
    serializedResponse.transports = response.getTransports?.() || [];
  } else {
    serializedResponse.authenticatorData = encodeBase64Url(response.authenticatorData);
    serializedResponse.signature = encodeBase64Url(response.signature);
    serializedResponse.userHandle = response.userHandle ? encodeBase64Url(response.userHandle) : null;
  }
  return {
    id: credential.id,
    rawId: encodeBase64Url(credential.rawId),
    type: credential.type,
    response: serializedResponse,
    clientExtensionResults: credential.getClientExtensionResults(),
    authenticatorAttachment: credential.authenticatorAttachment,
  };
}

export async function registerPasskey() {
  const { options, challenge_id: challengeId } = await base44.auth.passkeyRegistrationOptions();
  const credential = await navigator.credentials.create({ publicKey: decodeCredentialOptions(options) });
  if (!credential) throw new Error('Passkey setup was cancelled.');
  return base44.auth.verifyPasskeyRegistration(challengeId, serializeCredential(credential));
}

export async function signInWithPasskey() {
  const { options, challenge_id: challengeId } = await base44.auth.passkeyAuthenticationOptions();
  const credential = await navigator.credentials.get({ publicKey: decodeCredentialOptions(options) });
  if (!credential) throw new Error('Passkey sign-in was cancelled.');
  return base44.auth.verifyPasskeyAuthentication(challengeId, serializeCredential(credential));
}
