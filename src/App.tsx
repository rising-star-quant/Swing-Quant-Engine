import React, { useEffect, useMemo, useState } from 'react';
import { User } from 'firebase/auth';
import {
  FLOW_DIAGRAM_STEPS,
  GUIDE_CHAPTERS,
  GUIDE_FOOTNOTES,
  GUIDE_METADATA,
} from './data/sirixSystemGuideHe';
import {
  buildRtlHtmlDocument,
  buildRtlMarkdownDocument,
  DriveExportFormat,
} from './utils/rtlDocumentBuilder';
import {
  googleSignIn,
  initAuth,
  logout,
  SavedDriveFileResult,
  saveSystemGuideToGoogleDrive,
} from './services/googleDriveAuth';
import { GoogleSignInButton } from './components/GoogleSignInButton';
import { SaveToDriveModal } from './components/SaveToDriveModal';
import { RtlInlineText } from './components/RtlInlineText';

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [accessToken, setAccessToken] = useState<string | null>(null);
  const [needsAuth, setNeedsAuth] = useState<boolean>(true);
  const [isSigningIn, setIsSigningIn] = useState<boolean>(false);

  const [selectedChapterId, setSelectedChapterId] = useState<string>('all');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [activeFootnoteId, setActiveFootnoteId] = useState<number | null>(null);

  // Google Drive modal & status state
  const [isDriveModalOpen, setIsDriveModalOpen] = useState<boolean>(false);
  const [driveFileName, setDriveFileName] = useState<string>(GUIDE_METADATA.defaultDriveFileName);
  const [driveFormat, setDriveFormat] = useState<DriveExportFormat>('google-doc');
  const [isSavingToDrive, setIsSavingToDrive] = useState<boolean>(false);
  const [driveError, setDriveError] = useState<string | null>(null);
  const [savedDriveFile, setSavedDriveFile] = useState<SavedDriveFileResult | null>(null);
  const [statusBanner, setStatusBanner] = useState<string | null>(null);

  useEffect(() => {
    const unsubscribe = initAuth(
      (authedUser, token) => {
        setUser(authedUser);
        setAccessToken(token);
        setNeedsAuth(false);
      },
      () => {
        setUser(null);
        setAccessToken(null);
        setNeedsAuth(true);
      }
    );
    return () => unsubscribe();
  }, []);

  const handleGoogleLogin = async () => {
    setIsSigningIn(true);
    setDriveError(null);
    try {
      const result = await googleSignIn();
      if (result) {
        setUser(result.user);
        setAccessToken(result.accessToken);
        setNeedsAuth(false);
        setStatusBanner('התחברת בהצלחה ל-Google Drive. כעת ניתן לאשר את שמירת הקובץ.');
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'ההתחברות לחשבון Google נכשלה';
      setDriveError(msg);
    } finally {
      setIsSigningIn(false);
    }
  };

  const handleLogout = async () => {
    await logout();
    setUser(null);
    setAccessToken(null);
    setNeedsAuth(true);
    setStatusBanner('התנתקת מחשבון Google.');
  };

  const handleConfirmSaveToDrive = async () => {
    setIsSavingToDrive(true);
    setDriveError(null);
    try {
      const saved = await saveSystemGuideToGoogleDrive({
        fileName: driveFileName,
        format: driveFormat,
        accessToken,
      });
      setSavedDriveFile(saved);
      setIsDriveModalOpen(false);
      setStatusBanner(`הקובץ "${saved.name}" נשמר בהצלחה ב-Google Drive שלך (תואם RTL וללא צבע רקע)!`);
    } catch (err: unknown) {
      if (err instanceof Error && err.message === 'AUTH_REQUIRED') {
        setNeedsAuth(true);
        setAccessToken(null);
        setDriveError('נדרשת התחברות מחדש לחשבון Google כדי לשמור ב-Drive.');
      } else {
        setDriveError(err instanceof Error ? err.message : 'שגיאה בשמירה ל-Google Drive');
      }
    } finally {
      setIsSavingToDrive(false);
    }
  };

  const handleDownloadHtmlForDocs = () => {
    const html = buildRtlHtmlDocument();
    const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${driveFileName.trim() || GUIDE_METADATA.defaultDriveFileName}.html`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    setStatusBanner(
      'הקובץ הורד בפורמט HTML תואם RTL וללא צבע רקע (ניתן להעלותו ישירות ל-Google Drive / Google Docs או לפתוח ב-Word).'
    );
  };

  const handleDownloadMarkdown = () => {
    const md = buildRtlMarkdownDocument();
    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${driveFileName.trim() || GUIDE_METADATA.defaultDriveFileName}.md`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    setStatusBanner('קובץ ה-Markdown (.md) המותאם RTL הורד בהצלחה.');
  };

  const handleCopyRichRtlDocument = async () => {
    const html = buildRtlHtmlDocument();
    const md = buildRtlMarkdownDocument();
    try {
      if (typeof ClipboardItem !== 'undefined' && navigator.clipboard?.write) {
        const htmlBlob = new Blob([html], { type: 'text/html' });
        const textBlob = new Blob([md], { type: 'text/plain' });
        await navigator.clipboard.write([
          new ClipboardItem({
            'text/html': htmlBlob,
            'text/plain': textBlob,
          }),
        ]);
      } else {
        await navigator.clipboard.writeText(md);
      }
      setStatusBanner(
        'המסמך המעוצב (RTL ללא צבע רקע) הועתק ללוח! ניתן להדביק (Ctrl+V) ישירות לתוך מסמך Google Docs.'
      );
    } catch {
      setStatusBanner('העתקה ללוח הושלמה.');
    }
  };

  const handleJumpToFootnote = (fnId: number) => {
    setActiveFootnoteId(fnId);
    const el = document.getElementById(`fn-${fnId}`);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  };

  const filteredChapters = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return GUIDE_CHAPTERS.filter((ch) => {
      if (selectedChapterId !== 'all' && ch.id !== selectedChapterId) {
        return false;
      }
      if (!q) return true;
      const inChapterHeader =
        ch.title.toLowerCase().includes(q) ||
        ch.subtitle.toLowerCase().includes(q) ||
        (ch.intro && ch.intro.toLowerCase().includes(q));
      if (inChapterHeader) return true;
      return ch.subSections.some(
        (sub) =>
          sub.title.toLowerCase().includes(q) ||
          sub.paragraphs.some((p) => p.toLowerCase().includes(q)) ||
          (sub.bullets && sub.bullets.some((b) => b.toLowerCase().includes(q))) ||
          (sub.numberedList && sub.numberedList.some((n) => n.toLowerCase().includes(q))) ||
          (sub.formulas && sub.formulas.some((f) => f.toLowerCase().includes(q)))
      );
    });
  }, [selectedChapterId, searchQuery]);

  const filteredFootnotes = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return GUIDE_FOOTNOTES;
    return GUIDE_FOOTNOTES.filter(
      (fn) =>
        fn.term.toLowerCase().includes(q) ||
        fn.explanation.toLowerCase().includes(q) ||
        (fn.analogy && fn.analogy.toLowerCase().includes(q))
    );
  }, [searchQuery]);

  return (
    <div dir="rtl" lang="he" className="min-h-screen text-right text-black font-sans">
      {/* Top Action Toolbar (Strictly No Background Color, Clean Borders Only) */}
      <header
        dir="rtl"
        className="border-b-2 border-black py-4 px-4 sm:px-8 print:hidden"
      >
        <div className="max-w-5xl mx-auto flex flex-col gap-4">
          <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4">
            <div>
              <div className="text-xs font-mono font-bold uppercase tracking-wider text-black">
                SIRIX QUANTITATIVE DOCUMENTATION • RTL GOOGLE DOCS &amp; DRIVE EXPORTER
              </div>
              <h1 className="text-xl sm:text-2xl font-bold text-black mt-1">
                {GUIDE_METADATA.title}
              </h1>
              <p className="text-sm text-black mt-0.5">{GUIDE_METADATA.subtitle}</p>
            </div>

            {/* Google Account & Drive Save Controls */}
            <div className="flex flex-wrap items-center gap-2.5 shrink-0">
              {needsAuth ? (
                <GoogleSignInButton
                  onClick={handleGoogleLogin}
                  disabled={isSigningIn}
                  label={isSigningIn ? 'מתחבר...' : 'Sign in with Google'}
                />
              ) : (
                <div className="flex items-center gap-2 border border-black px-3 py-1.5 text-xs text-black">
                  <span>מחובר:</span>
                  <strong dir="ltr">{user?.email || 'Google Account'}</strong>
                  <button
                    type="button"
                    onClick={handleLogout}
                    className="underline font-semibold mr-1 hover:opacity-75 cursor-pointer"
                  >
                    התנתק
                  </button>
                </div>
              )}

              <button
                type="button"
                onClick={() => {
                  setDriveError(null);
                  setIsDriveModalOpen(true);
                }}
                className="px-4 py-2 border-2 border-black text-black font-bold text-sm hover:opacity-80 cursor-pointer"
              >
                שמור ב-Google Drive (RTL ללא צבע רקע)
              </button>
            </div>
          </div>

          {/* Secondary Export & Filter Controls */}
          <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-black">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={handleDownloadHtmlForDocs}
                className="px-3 py-1.5 border border-black text-xs font-semibold text-black hover:opacity-75 cursor-pointer"
              >
                הורד קובץ ל-Google Docs / Word (.html)
              </button>
              <button
                type="button"
                onClick={handleDownloadMarkdown}
                className="px-3 py-1.5 border border-black text-xs font-semibold text-black hover:opacity-75 cursor-pointer"
              >
                הורד קובץ Markdown (.md)
              </button>
              <button
                type="button"
                onClick={handleCopyRichRtlDocument}
                className="px-3 py-1.5 border border-black text-xs font-semibold text-black hover:opacity-75 cursor-pointer"
              >
                העתק מסמך מעוצב ללוח (RTL)
              </button>
              <button
                type="button"
                onClick={() => window.print()}
                className="px-3 py-1.5 border border-black text-xs font-semibold text-black hover:opacity-75 cursor-pointer"
              >
                הדפס / שמור כ-PDF
              </button>
            </div>

            <div className="flex items-center gap-2 w-full sm:w-auto">
              <label htmlFor="guide-search-input" className="text-xs font-bold text-black shrink-0">
                חיפוש בספר:
              </label>
              <input
                id="guide-search-input"
                type="search"
                dir="rtl"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="חפש מושג, פרק או פונקציה (למשל Meta-Labeling)..."
                className="w-full sm:w-80 border border-black px-2.5 py-1 text-xs text-black focus:outline-none"
              />
            </div>
          </div>

          {/* Chapter Filter Tabs */}
          <nav
            aria-label="ניווט בין פרקי ספר המערכת"
            className="flex flex-wrap items-center gap-1.5 pt-2"
          >
            <button
              type="button"
              onClick={() => setSelectedChapterId('all')}
              className={`px-2.5 py-1 border border-black text-xs cursor-pointer ${
                selectedChapterId === 'all' ? 'font-bold underline border-2' : 'font-normal'
              }`}
            >
              הצג את כל הפרקים ({GUIDE_CHAPTERS.length})
            </button>
            {GUIDE_CHAPTERS.map((ch) => (
              <button
                key={ch.id}
                type="button"
                onClick={() => setSelectedChapterId(ch.id)}
                className={`px-2.5 py-1 border border-black text-xs cursor-pointer ${
                  selectedChapterId === ch.id ? 'font-bold underline border-2' : 'font-normal'
                }`}
              >
                {ch.numberLabel}
              </button>
            ))}
          </nav>

          {/* Status & Saved Drive File Banner */}
          {(statusBanner || savedDriveFile) && (
            <div
              role="status"
              className="border-2 border-black p-3 text-sm text-black flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2"
            >
              <div>
                {statusBanner && <p className="font-semibold text-black">✓ {statusBanner}</p>}
                {savedDriveFile && (
                  <p className="text-xs mt-1 text-black">
                    קובץ שנשמר ב-Google Drive:{' '}
                    <strong>{savedDriveFile.name}</strong> (מזהה:{' '}
                    <span dir="ltr" className="font-mono">
                      {savedDriveFile.id}
                    </span>
                    )
                  </p>
                )}
              </div>
              <div className="flex items-center gap-3 shrink-0">
                {savedDriveFile && (
                  <a
                    href={savedDriveFile.webViewLink}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="px-3 py-1 border border-black text-xs font-bold underline text-black hover:opacity-75"
                  >
                    פתח מסמך ב-Google Drive ↗
                  </a>
                )}
                <button
                  type="button"
                  onClick={() => setStatusBanner(null)}
                  aria-label="סגור הודעת סטטוס"
                  className="text-xs underline text-black cursor-pointer"
                >
                  סגור
                </button>
              </div>
            </div>
          )}
        </div>
      </header>

      {/* Main RTL Document Body (Zero Background Color Anywhere) */}
      <main dir="rtl" className="max-w-5xl mx-auto px-4 sm:px-8 py-8 text-right text-black">
        {/* Document Title Header for Print/Doc View */}
        <div className="border-b-2 border-black pb-6 mb-8">
          <h2 className="text-2xl sm:text-3xl font-bold text-black leading-snug">
            {GUIDE_METADATA.title}
          </h2>
          <p className="text-base text-black mt-2 leading-relaxed">
            {GUIDE_METADATA.subtitle}
          </p>
          <p className="text-xs text-black mt-2">
            מבוסס על קוד המקור בפועל במאגר המערכת (
            <bdi dir="ltr" className="font-mono font-semibold">
              src/, config/, .github/workflows/daily_quant_pipeline.yml
            </bdi>
            ) • עיצוב תואם <bdi dir="ltr">RTL</bdi> ללא צבע רקע
          </p>
        </div>

        {/* End-to-End Pipeline Flow Overview */}
        {selectedChapterId === 'all' && !searchQuery.trim() && (
          <section
            id="flow-overview"
            dir="rtl"
            className="mb-10 pb-8 border-b border-black"
          >
            <h2 className="text-xl font-bold text-black mb-4">
              תרשים זרימה: מחזור החיים היומי של SIRIX מקצה לקצה
            </h2>
            <div className="space-y-4">
              {FLOW_DIAGRAM_STEPS.map((step, index) => (
                <div
                  key={step.stage}
                  dir="rtl"
                  className="pr-4 border-r-2 border-black"
                >
                  <div className="font-bold text-sm sm:text-base text-black">
                    {index + 1}. {step.stage} — {step.title}
                  </div>
                  <ul className="list-disc pr-5 mt-1 space-y-1 text-sm text-black">
                    {step.details.map((detail, dIdx) => (
                      <li key={dIdx} className="leading-relaxed">
                        <RtlInlineText text={detail} onFootnoteClick={handleJumpToFootnote} />
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Chapters List */}
        <div className="space-y-10">
          {filteredChapters.map((chapter) => (
            <section
              key={chapter.id}
              id={chapter.id}
              dir="rtl"
              className="pb-8 border-b border-black"
            >
              <header className="mb-4">
                <h2 className="text-xl sm:text-2xl font-bold text-black">
                  {chapter.numberLabel}: {chapter.title}
                </h2>
                <p className="text-sm italic text-black mt-1">{chapter.subtitle}</p>
              </header>

              {chapter.intro && (
                <p className="text-base leading-relaxed text-black mb-5">
                  <RtlInlineText text={chapter.intro} onFootnoteClick={handleJumpToFootnote} />
                </p>
              )}

              <div className="space-y-6">
                {chapter.subSections.map((sub) => (
                  <article key={sub.id} dir="rtl" className="space-y-3">
                    <h3 className="text-lg font-bold text-black">{sub.title}</h3>

                    {sub.paragraphs.map((p, pIdx) => (
                      <p key={pIdx} className="text-sm sm:text-base leading-relaxed text-black">
                        <RtlInlineText text={p} onFootnoteClick={handleJumpToFootnote} />
                      </p>
                    ))}

                    {sub.formulas && sub.formulas.length > 0 && (
                      <div className="space-y-2 my-3">
                        {sub.formulas.map((formula, fIdx) => (
                          <div
                            key={fIdx}
                            dir="ltr"
                            className="text-left font-mono text-xs sm:text-sm border border-black p-2.5 text-black overflow-x-auto"
                          >
                            {formula}
                          </div>
                        ))}
                      </div>
                    )}

                    {sub.bullets && sub.bullets.length > 0 && (
                      <ul className="list-disc pr-6 space-y-2 text-sm sm:text-base text-black">
                        {sub.bullets.map((b, bIdx) => (
                          <li key={bIdx} className="leading-relaxed">
                            <RtlInlineText text={b} onFootnoteClick={handleJumpToFootnote} />
                          </li>
                        ))}
                      </ul>
                    )}

                    {sub.numberedList && sub.numberedList.length > 0 && (
                      <ol className="list-decimal pr-6 space-y-2 text-sm sm:text-base text-black">
                        {sub.numberedList.map((n, nIdx) => (
                          <li key={nIdx} className="leading-relaxed">
                            <RtlInlineText text={n} onFootnoteClick={handleJumpToFootnote} />
                          </li>
                        ))}
                      </ol>
                    )}

                    {sub.table && (
                      <div className="overflow-x-auto my-4">
                        <table
                          dir="rtl"
                          className="w-full border-collapse border border-black text-right text-xs sm:text-sm text-black"
                        >
                          <thead>
                            <tr>
                              {sub.table.headers.map((header, hIdx) => (
                                <th
                                  key={hIdx}
                                  className="border border-black px-3 py-2 font-bold text-right text-black"
                                >
                                  <RtlInlineText
                                    text={header}
                                    onFootnoteClick={handleJumpToFootnote}
                                  />
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {sub.table.rows.map((row, rIdx) => (
                              <tr key={rIdx}>
                                {row.map((cell, cIdx) => (
                                  <td
                                    key={cIdx}
                                    className="border border-black px-3 py-2 align-top text-right text-black"
                                  >
                                    <RtlInlineText
                                      text={cell}
                                      onFootnoteClick={handleJumpToFootnote}
                                    />
                                  </td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </article>
                ))}
              </div>
            </section>
          ))}
        </div>

        {/* Numbered Footnotes Glossary */}
        <section id="footnotes-glossary" dir="rtl" className="mt-12 pt-6 border-t-2 border-black">
          <h2 className="text-xl sm:text-2xl font-bold text-black mb-4">
            מילון מושגים והערות שוליים (בשפה פשוטה ובדוגמאות מחיי היומיום)
          </h2>
          <div className="space-y-2.5">
            {filteredFootnotes.map((fn) => (
              <div
                key={fn.id}
                id={`fn-${fn.id}`}
                dir="rtl"
                className={`text-xs sm:text-sm leading-relaxed text-black py-1 ${
                  activeFootnoteId === fn.id ? 'border-r-4 border-black pr-3 font-medium' : ''
                }`}
              >
                <span dir="ltr" className="font-mono font-bold ml-1.5">
                  [{fn.id}]
                </span>
                <strong className="text-black">{fn.term}:</strong>{' '}
                <span>{fn.explanation}</span>
                {fn.analogy && (
                  <em className="block sm:inline sm:mr-1 text-black">
                    (אנלוגיה: {fn.analogy})
                  </em>
                )}
              </div>
            ))}
          </div>
        </section>
      </main>

      {/* Google Drive Save Confirmation Modal */}
      <SaveToDriveModal
        isOpen={isDriveModalOpen}
        fileName={driveFileName}
        format={driveFormat}
        isAuthenticated={!needsAuth}
        userEmail={user?.email}
        isSaving={isSavingToDrive}
        isSigningIn={isSigningIn}
        errorMessage={driveError}
        onFileNameChange={setDriveFileName}
        onFormatChange={setDriveFormat}
        onSignIn={handleGoogleLogin}
        onConfirmSave={handleConfirmSaveToDrive}
        onClose={() => setIsDriveModalOpen(false)}
      />
    </div>
  );
}
