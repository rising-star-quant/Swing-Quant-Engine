import { getApp, getApps, initializeApp } from 'firebase/app';
import {
  getAuth,
  GoogleAuthProvider,
  onAuthStateChanged,
  signInWithPopup,
  User,
} from 'firebase/auth';
import firebaseConfig from '../../firebase-applet-config.json';
import {
  buildGoogleDriveMultipartBody,
  DriveExportFormat,
} from '../utils/rtlDocumentBuilder';

export const SCOPES = ['https://www.googleapis.com/auth/drive.file'];

const app = getApps().length > 0 ? getApp() : initializeApp(firebaseConfig);
const auth = getAuth(app);

const provider = new GoogleAuthProvider();
for (const scope of SCOPES) {
  provider.addScope(scope);
}

// Flag to indicate if we are in the middle of a sign-in flow.
let isSigningIn = false;
// Cache the access token strictly in memory (never in localStorage/sessionStorage).
let cachedAccessToken: string | null = null;

export const initAuth = (
  onAuthSuccess?: (user: User, token: string) => void,
  onAuthFailure?: () => void
) => {
  return onAuthStateChanged(auth, async (user: User | null) => {
    if (user) {
      if (cachedAccessToken) {
        if (onAuthSuccess) onAuthSuccess(user, cachedAccessToken);
      } else if (!isSigningIn) {
        cachedAccessToken = null;
        if (onAuthFailure) onAuthFailure();
      }
    } else {
      cachedAccessToken = null;
      if (onAuthFailure) onAuthFailure();
    }
  });
};

export const googleSignIn = async (): Promise<{ user: User; accessToken: string } | null> => {
  try {
    isSigningIn = true;
    const result = await signInWithPopup(auth, provider);
    const credential = GoogleAuthProvider.credentialFromResult(result);
    if (!credential?.accessToken) {
      throw new Error('Failed to obtain Google Drive access token from Google Sign-In');
    }
    cachedAccessToken = credential.accessToken;
    return { user: result.user, accessToken: cachedAccessToken };
  } catch (error: unknown) {
    console.error('Google Sign-In error:', error);
    throw error;
  } finally {
    isSigningIn = false;
  }
};

export const getAccessToken = async (): Promise<string | null> => {
  return cachedAccessToken;
};

export const logout = async (): Promise<void> => {
  await auth.signOut();
  cachedAccessToken = null;
};

export interface SavedDriveFileResult {
  id: string;
  name: string;
  webViewLink: string;
  mimeType: string;
}

/**
 * Uploads the RTL-formatted System Explanation Guide (with zero background color)
 * directly to the authenticated user's Google Drive using the `drive.file` scope.
 */
export async function saveSystemGuideToGoogleDrive(options: {
  fileName: string;
  format: DriveExportFormat;
  accessToken?: string | null;
}): Promise<SavedDriveFileResult> {
  const token = options.accessToken || (await getAccessToken());
  if (!token) {
    throw new Error('AUTH_REQUIRED');
  }

  const multipart = buildGoogleDriveMultipartBody({
    fileName: options.fileName,
    format: options.format,
  });

  const response = await fetch(
    'https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name,webViewLink,mimeType',
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': multipart.contentTypeHeader,
      },
      body: multipart.body,
    }
  );

  if (response.status === 401 || response.status === 403) {
    cachedAccessToken = null;
    throw new Error('AUTH_REQUIRED');
  }

  if (!response.ok) {
    const errText = await response.text();
    throw new Error(`שגיאה בשמירה ל-Google Drive (${response.status}): ${errText}`);
  }

  const data = (await response.json()) as {
    id?: string;
    name?: string;
    webViewLink?: string;
    mimeType?: string;
  };

  const fileId = data.id || '';
  const defaultLink =
    options.format === 'google-doc'
      ? `https://docs.google.com/document/d/${fileId}/edit`
      : `https://drive.google.com/file/d/${fileId}/view`;

  return {
    id: fileId,
    name: data.name || options.fileName,
    webViewLink: data.webViewLink || defaultLink,
    mimeType: data.mimeType || 'application/vnd.google-apps.document',
  };
}
