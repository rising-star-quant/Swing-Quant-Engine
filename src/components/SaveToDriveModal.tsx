import React from 'react';
import { DriveExportFormat } from '../utils/rtlDocumentBuilder';
import { GoogleSignInButton } from './GoogleSignInButton';

interface SaveToDriveModalProps {
  isOpen: boolean;
  fileName: string;
  format: DriveExportFormat;
  isAuthenticated: boolean;
  userEmail?: string | null;
  isSaving: boolean;
  isSigningIn: boolean;
  errorMessage: string | null;
  onFileNameChange: (name: string) => void;
  onFormatChange: (format: DriveExportFormat) => void;
  onSignIn: () => void;
  onConfirmSave: () => void;
  onClose: () => void;
}

export const SaveToDriveModal: React.FC<SaveToDriveModalProps> = ({
  isOpen,
  fileName,
  format,
  isAuthenticated,
  userEmail,
  isSaving,
  isSigningIn,
  errorMessage,
  onFileNameChange,
  onFormatChange,
  onSignIn,
  onConfirmSave,
  onClose,
}) => {
  if (!isOpen) return null;

  return (
    <div
      dir="rtl"
      role="dialog"
      aria-modal="true"
      aria-labelledby="drive-modal-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 border-black"
    >
      <div className="w-full max-w-lg border-2 border-black p-6 text-right text-black bg-white shadow-xl">
        <div className="flex items-center justify-between border-b border-black pb-3 mb-4">
          <h2 id="drive-modal-title" className="text-lg font-bold text-black">
            אישור שמירת ספר המערכת ב-Google Drive
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="סגור חלון שמירה ל-Google Drive"
            className="px-2.5 py-1 border border-black text-sm font-bold text-black hover:opacity-75 cursor-pointer"
          >
            ✕
          </button>
        </div>

        <p className="text-sm text-black mb-4 leading-relaxed">
          פעולה זו תיצור קובץ חדש בחשבון ה-Google Drive שלך עם ספר המערכת המלא של{' '}
          <strong dir="ltr">SIRIX (Swing Quant Engine)</strong> בעברית, עם יישור מלא מימין לשמאל
          (<strong dir="ltr">RTL</strong>) ו<strong>ללא צבע רקע כלל</strong>.
        </p>

        <div className="mb-4">
          <label htmlFor="drive-file-name-input" className="block text-sm font-bold text-black mb-1">
            שם הקובץ ב-Google Drive:
          </label>
          <input
            id="drive-file-name-input"
            type="text"
            dir="rtl"
            value={fileName}
            onChange={(e) => onFileNameChange(e.target.value)}
            className="w-full border border-black px-3 py-2 text-sm text-black focus:outline-none"
            placeholder="ספר מערכת מקיף - SIRIX Swing Quant Engine"
          />
        </div>

        <div className="mb-5">
          <label htmlFor="drive-format-select" className="block text-sm font-bold text-black mb-1">
            פורמט שמירה ב-Drive:
          </label>
          <select
            id="drive-format-select"
            dir="rtl"
            value={format}
            onChange={(e) => onFormatChange(e.target.value as DriveExportFormat)}
            className="w-full border border-black px-3 py-2 text-sm text-black focus:outline-none"
          >
            <option value="google-doc">
              מסמך Google Docs עריך (מותאם RTL מקורי וללא צבע רקע) — מומלץ
            </option>
            <option value="html">קובץ HTML תואם RTL ו-Word (.html)</option>
            <option value="markdown">קובץ Markdown תואם RTL (.md)</option>
          </select>
        </div>

        {errorMessage && (
          <div
            role="alert"
            className="mb-4 p-3 border border-black text-sm text-black font-medium"
          >
            ⚠️ {errorMessage}
          </div>
        )}

        {!isAuthenticated ? (
          <div className="border-t border-black pt-4 flex flex-col gap-3">
            <p className="text-xs text-black">
              כדי לשמור את הקובץ ב-Google Drive שלך, יש להתחבר תחילה לחשבון Google:
            </p>
            <div className="flex items-center justify-between gap-3">
              <GoogleSignInButton
                onClick={onSignIn}
                disabled={isSigningIn}
                label={isSigningIn ? 'מתחבר אל Google...' : 'Sign in with Google'}
              />
              <button
                type="button"
                onClick={onClose}
                className="px-4 py-2 border border-black text-sm font-medium text-black hover:opacity-75 cursor-pointer"
              >
                ביטול
              </button>
            </div>
          </div>
        ) : (
          <div className="border-t border-black pt-4">
            {userEmail && (
              <p className="text-xs text-black mb-3">
                מחובר כעת בתור: <strong dir="ltr">{userEmail}</strong>
              </p>
            )}
            <div className="flex items-center justify-end gap-3">
              <button
                type="button"
                onClick={onClose}
                disabled={isSaving}
                className="px-4 py-2 border border-black text-sm font-medium text-black hover:opacity-75 cursor-pointer"
              >
                ביטול
              </button>
              <button
                type="button"
                onClick={onConfirmSave}
                disabled={isSaving || !fileName.trim()}
                className="px-5 py-2 border-2 border-black text-sm font-bold text-black hover:opacity-80 disabled:opacity-50 cursor-pointer"
              >
                {isSaving ? 'שומר ב-Google Drive...' : 'אשר ושמור ב-Google Drive'}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
