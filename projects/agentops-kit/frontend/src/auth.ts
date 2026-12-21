import { Amplify } from "aws-amplify";
import {
  confirmSignIn,
  fetchAuthSession,
  getCurrentUser as amplifyGetCurrentUser,
  signIn as amplifySignIn,
  signOut as amplifySignOut,
} from "aws-amplify/auth";

const POOL_ID = import.meta.env.VITE_COGNITO_USER_POOL_ID || "";
const CLIENT_ID = import.meta.env.VITE_COGNITO_CLIENT_ID || "";

let configured = false;

function configureAuth() {
  if (configured) return;
  Amplify.configure({
    Auth: {
      Cognito: {
        userPoolId: POOL_ID,
        userPoolClientId: CLIENT_ID,
        signUpVerificationMethod: "code",
      },
    },
  });
  configured = true;
}

export async function signIn(username: string, password: string) {
  configureAuth();
  return amplifySignIn({ username, password });
}

export function completeNewPassword(password: string, userAttributes: Record<string, string>) {
  return confirmSignIn({ challengeResponse: password, options: { userAttributes } });
}

export async function signOut(): Promise<void> {
  await amplifySignOut();
}

export async function getIdToken(): Promise<string | null> {
  try {
    configureAuth();
    const session = await fetchAuthSession();
    return session.tokens?.idToken?.toString() || null;
  } catch {
    return null;
  }
}

export interface AuthUser {
  username: string;
  userId: string;
  isAdmin: boolean;
}

export async function getCurrentUser(): Promise<AuthUser | null> {
  try {
    configureAuth();
    const user = await amplifyGetCurrentUser();
    const { tokens } = await fetchAuthSession();
    if (!tokens?.idToken) return null;
    const groups = tokens.idToken.payload["cognito:groups"];
    return {
      username: user.signInDetails?.loginId || user.username,
      userId: user.userId,
      isAdmin: Array.isArray(groups) && groups.includes("admin"),
    };
  } catch {
    return null;
  }
}
