export interface GuideTable {
  headers: string[];
  rows: string[][];
}

export interface GuideSubSection {
  id: string;
  title: string;
  paragraphs: string[];
  bullets?: string[];
  numberedList?: string[];
  formulas?: string[];
  table?: GuideTable;
}

export interface GuideChapter {
  id: string;
  numberLabel: string;
  title: string;
  subtitle: string;
  intro?: string;
  subSections: GuideSubSection[];
}

export interface GuideFootnote {
  id: number;
  term: string;
  explanation: string;
  analogy?: string;
}

export const GUIDE_METADATA = {
  title: 'ספר מערכת מקיף: מנוע המסחר הכמותי האוטונומי SIRIX (Swing Quant Engine)',
  subtitle:
    'מדריך מעשי, שקוף ומבוסס-קוד להבנת אופן הפעולה של המערכת מא׳ ועד ת׳ — מותאם לכתיבה מימין לשמאל (RTL) וללא צבע רקע',
  defaultDriveFileName: 'ספר מערכת מקיף - SIRIX Swing Quant Engine',
  lastUpdatedDate: '2026-12-02',
};

export const FLOW_DIAGRAM_STEPS: { stage: string; title: string; details: string[] }[] = [
  {
    stage: 'שלב 0',
    title: 'טריגר ותזמון (Trigger & Scheduling)',
    details: [
      'שעון GitHub Actions מתוזמן לשעה 21:47 UTC בימי שני עד שישי (47 דקות לאחר נעילת וול סטריט) או הרצה ידנית מבוקרת (workflow_dispatch).',
    ],
  },
  {
    stage: 'שלב 1',
    title: 'נעילה ובדיקת יום מסחר (Concurrency & Market Calendar Gate)',
    details: [
      'נעילת קובץ מערכת הפעלה (data/.eod_pipeline.lock) למניעת ריצה כפולה במקביל.',
      'בדיקת לוח חגים וימי מסחר של בורסת ניו-יורק (NYSE) באזור זמן America/New_York.',
      'בסוף שבוע או חג אמריקאי: יציאה נקייה במצב SKIPPED_MARKET_CLOSED ללא שגיאה.',
    ],
  },
  {
    stage: 'שלב 2',
    title: 'גילוי יקום המניות וסינון היגיינה (Universe Discovery & Hygiene)',
    details: [
      'משיכת כל ניירות הערך הפעילים מ-Alpaca (או גיבוי אוטומטי מ-StockAnalysis / iShares IWM).',
      'סינון קשיח: הסרת תעודות סל (ETFs), קרנות כספיות (MMFs) וקרנות אג"ח (Bond Funds).',
      'סינון מחיר מינימלי (>= $5.00) ומחזור דולרי יומי, וחלוקה ל-SP_400 (בינוניות) ו-RUT_2000 (קטנות).',
    ],
  },
  {
    stage: 'שלב 3',
    title: 'איסוף נתוני שוק ובקרת איכות (Data Ingestion & Settlement Gate)',
    details: [
      'סנכרון חכם לקבצי Parquet מקומיים: 500 ימי מסחר למניה חדשה או 7-10 ימים לעדכון יומי (Delta Sync).',
      'בדיקת יום חופף (t-1): זיהוי אוטומטי של פיצול מניה (Split) או דיבידנד ומשיכת 500 ימים מחדש.',
      'שער סליקה (T_0 Completeness): דרישה ל-98% כיסוי נתונים סופיים להיום (עד 3 ניסיונות בהמתנה של 10 דקות).',
    ],
  },
  {
    stage: 'שלב 4',
    title: 'חישוב אינדיקטורים, סינון ראשוני ודירוג (Screening & Scoring)',
    details: [
      'חישוב ממוצעים נעים (SMA 20/50/200), תנודתיות ויילדר (ATR 14), מומנטום מתוקנן, וחוזק יחסי מול מדד הייחוס.',
      'סינון נזילות ומרווח קנייה-מכירה (כולל תיקון חכם לעיוותי ציטוטים של אחרי שעות המסחר).',
      'ציון משוקלל (0 עד 100) ובחירת 15 המניות המובילות בכל מדד.',
    ],
  },
  {
    stage: 'שלב 5',
    title: 'סינון-על היסטורי (Meta-Labeling Walk-Forward Backtest)',
    details: [
      'הרצת סימולציה של 500 ימי מסחר אחורה על כל מועמדת תחת חוקי שלושת הגבולות.',
      'דרישת סף: לפחות 3 עסקאות עבר, תוחלת רווח חיובית (EV > 0) ואחוז הצלחה היסטורי >= 52%.',
      'חישוב מקדם שכנוע (Conviction Scalar) בין 0.50 ל-1.25.',
    ],
  },
  {
    stage: 'שלב 6',
    title: 'ניהול פוזיציות פתוחות והקצאת עסקאות חדשות (Reconciliation & Sizing)',
    details: [
      'פוזיציות קיימות: בדיקת סטופ-לוס, יעד רווח או גבול 14 יום; אם לא נסגרה — הקפצת סטופ השנדליר הנגרר למעלה.',
      'עסקאות חדשות: בדיקת מתג השבתה (Kill-Switch), תקרת חום תיק (6.0%) ומקסימום 10 פוזיציות מקבילות.',
      'חישוב כמות מניות לקנייה לפי שוויון תנודתיות (Volatility-Parity) ויתרת מזומן.',
    ],
  },
  {
    stage: 'שלב 7',
    title: 'שמירה אטומית, סנכרון ענן והתראות (Persistence, Cloud Sync & Telemetry)',
    details: [
      'כתיבה אטומית לקבצי JSON וייצוא טבלת בקרה מלאה של כל המניות שנסרקו (latest_screening_audit.csv).',
      'העלאת קבצי המצב ל-Google Cloud Storage ורענון זיכרון המטמון בשרת Cloud Run.',
      'שליחת דו"ח מנהלים מפורט לטלגרם באופן שאינו חוסם (Non-Blocking).',
    ],
  },
];

export const GUIDE_CHAPTERS: GuideChapter[] = [
  {
    id: 'intro',
    numberLabel: 'הקדמה',
    title: 'איך האלגוריתם חושב ופועל — במילים חופשיות',
    subtitle: 'הבנת הרעיון המרכזי, פילוסופיית ההשקעה ושיטת קבלת ההחלטות ללא מונחים טכניים',
    intro:
      'לפני שנצלול לשמות הקבצים ולנוסחאות המתמטיות, נבין בשפה פשוטה ובלי ז׳רגון טכני מה המערכת עושה, איך "המוח" שלה חושב, ולמה היא בנויה כפי שהיא בנויה.',
    subSections: [
      {
        id: 'intro-1',
        title: '1. איזו בעיה המערכת פותרת?',
        paragraphs: [
          'בבורסה האמריקאית נסחרות מדי יום אלפי חברות. סוחר אנושי שמנסה לעקוב אחרי כולן סובל משתי מגבלות אנושיות טבעיות: ראשית, מגבלת קשב — אי אפשר לבדוק ידנית 10,000 ניירות ערך בכל ערב, לסנן מתוכם קרנות לא רלוונטיות, ולבדוק איך כל מניה התנהגה בשנתיים האחרונות. שנית, רגשות והטיות — בני אדם נוטים להתאהב במניה מפסידה ("היא תכף תחזור לעלות"), למכור מניה מרוויחה מוקדם מדי מתוך פחד, או להמר על סכום גדול מדי בעסקה אחת מתוך התלהבות.',
          'מערכת SIRIX נבנתה כדי לפעול כמו ועדת השקעות אוטומטית, קרה וממושמעת לחלוטין. היא מתמקדת בסגנון מסחר שנקרא "מסחר סווינג" (Swing Trading)[^1] — כלומר, היא לא מנסה לקנות ולמכור מניות תוך שניות, וגם לא מחזיקה מניות לעשר שנים. המטרה שלה היא לזהות מניות איכותיות שבדיוק מתחילות תנועה חזקה למעלה ("פריצה"), להצטרף אליהן לתקופה קצרה של ימים בודדים עד שבועיים (עד 14 ימי מסחר), ולצאת מהן ברווח או בהפסד קטן ומבוקר.',
        ],
      },
      {
        id: 'intro-2',
        title: '2. איך "המוח" של האלגוריתם סורק את השוק בכל ערב?',
        paragraphs: [
          'בכל ערב, אחרי שהמסחר בוול סטריט נסגר והנתונים הסופיים מתייצבים, המערכת מתעוררת לבד ומבצעת תהליך סינון בצורת משפך בן חמישה שלבים:',
        ],
        bullets: [
          'שלב א׳ — ניקיון הרשימה (רק חברות אמיתיות וסחירות): המערכת פונה לבורסה ומושכת את כל ניירות הערך הפעילים. מיד בהתחלה היא מנפה החוצה כל דבר שאינו מניה רגילה של חברה עסקית: היא זורקת תעודות סל, קרנות כספיות וקרנות אג"ח, זורקת מניות זולות מאוד (מתחת ל-5 דולר) שמסוכן לסחור בהן, וזורקת מניות שאין בהן מספיק קונים ומוכרים מדי יום. בסוף השלב הזה נשארות רק מניות "נקיות" של חברות בינוניות וקטנות שיש בהן מסחר ער.',
          'שלב ב׳ — חיפוש מומנטום ופריצה: עבור כל מניה שעברה את הסינון הראשוני, האלגוריתם שואל שלוש שאלות: (1) האם המגמה הכללית שלה חיובית (מעל הממוצע של חצי השנה והחודשיים האחרונים)? (2) האם היא חזקה יותר ממדד הייחוס שלה ב-60 הימים האחרונים? (3) האם קורה בה משהו מיוחד היום — שבירת שיא של השבועות האחרונים בליווי כניסת מחזור מסחר גבוה מהרגיל שמעיד על פעילות מוסדית?',
          'שלב ג׳ — דירוג ובחירת המצטיינות: מניות שענו "כן" על כל השאלות מקבלות ציון משוקלל בין 0 ל-100. האלגוריתם לוקח רק את 15 המניות בעלות הציון הגבוה ביותר בכל קבוצת גודל (מדד).',
          'שלב ד׳ — מבחן ההיסטוריה ("תוכיחי שזה עובד אצלך"): גם אם מניה נראית מושלמת היום, המערכת לא קונה אותה מיד. היא מריצה עליה סימולציה מהירה של שנתיים אחורה (500 ימי מסחר) ובודקת: "בפעמים הקודמות שבהן המניה הספציפית הזו הראתה בדיוק את אותם סימני פריצה, האם עסקה כזו הסתיימה ברווח?". אם מתברר שבהיסטוריה המניה הזו נוטה "לזייף" פריצות ולהפסיד כסף, המערכת מטילה עליה וטו ופוסלת אותה. רק מניה שהוכיחה תוחלת רווח חיובית ואחוזי הצלחה גבוהים בעבר (לפחות 52%) מקבלת אישור סופי.',
          'שלב ה׳ — כמה כסף להשקיע? (ניהול סיכונים קפדני): המערכת מנהלת תיק וירטואלי (Shadow Portfolio)[^2] שמתחיל מ-100,000 דולר. לפני כל קנייה, היא מחשבת כמה המניה תנודתית וקובעת מראש באיזה מחיר היא תחתוך הפסד אם המניה תרד. לפי המרחק למחיר קטיעת ההפסד, המערכת קובעת כמה מניות לקנות כך שגם אם העסקה תיכשל, התיק כולו יפסיד סביב 1% בלבד. בנוסף, סך כל הסיכון הפתוח של כל המניות בתיק יחד לעולם לא יעלה על 6% משווי התיק.',
        ],
      },
      {
        id: 'intro-3',
        title: '3. איך האלגוריתם שומר על הכסף אחרי הקנייה ולמה הוא פועל ב-Zero-Override?',
        paragraphs: [
          'ברגע שמניה נכנסת לתיק, מוצמדים לה שלושה גבולות אוטומטיים: (1) רצפת הגנה עולה (Stop-Loss נגרר) שיכולה רק לעלות בכל יום שבו המניה שוברת שיא חדש ונועלת רווחים; (2) תקרת יעד רווח (Take-Profit) למימוש רווח כשהמניה מגיעה ליעד; (3) שעון עצר של 14 ימי מסחר (Time-Stop) שסוגר מניה מדשדשת כדי לשחרר את ההון.',
          'המערכת בנויה לפי עקרון ה-Zero-Override[^3] (אפס התערבות ידנית בהחלטות מסחר) בהשראת ג׳ים סימונס וקרנות הגידור הכמותיות המובילות בעולם. המשתמש יכול לצפות בדשבורד בשקיפות מלאה, לשנות הגדרות סיכון כלליות או להפעיל "מתג השבתה" (Kill-Switch)[^4] שעוצר קניות חדשות — אך אין כפתור שמאפשר "להכריח" את האלגוריתם לקנות מניה שפסל או לבטל רצפת הגנה של מניה מפסידה.',
        ],
      },
    ],
  },
  {
    id: 'chapter-1',
    numberLabel: 'פרק 1',
    title: 'התנעה, תזמון ובדיקת לוח המסחר (Trigger, Concurrency & Market Calendar Gate)',
    subtitle: 'כיצד המערכת מתעוררת לפעולה, מונעת ריצות כפולות ומזהה חגים וימי מסחר בבורסת ניו-יורק',
    subSections: [
      {
        id: 'ch1-1',
        title: '1.1 תזמון הריצה היומית ב-GitHub Actions',
        paragraphs: [
          'קובץ התזמון הראשי של המערכת נמצא בנתיב (.github/workflows/daily_quant_pipeline.yml). המערכת מוגדרת לרוץ בשתי דרכים:',
        ],
        bullets: [
          'הרצה אוטומטית מתוזמנת (schedule): הגדרת השעון היא cron: "47 21 * * 1-5". המערכת מתעוררת בימים שני עד שישי בשעה 21:47 לפי שעון UTC[^5] (כ-47 דקות לאחר נעילת המסחר הרשמית בוול סטריט בשעה 16:00 שעון ניו-יורק). הבחירה בדקה ה-47 (ולא בשעה עגולה כמו 21:00 או 22:00) היא הגנה הנדסית מכוונת לעקיפת עומסי השרתים של GitHub Actions בתחילת שעה עגולה ולהבטחת השלמת סליקת מחירי הסגירה.',
          'הרצה ידנית מבוקרת (workflow_dispatch): מפעיל המערכת יכול להפעיל ריצה ידנית ולבחור פרמטרים כגון target_stage (הרצת כל השלבים all או שלב בודד universe, ingest, evaluate, notify), מצב dry_run (הרצת ניסיון ללא שינוי קובצי התיק), force_run (עקיפת בדיקת יום מסחר), target_date (תאריך YYYY-MM-DD לשחזור), או איפוס תיק מבוקר (reset_portfolio עם קוד האישור RESET_PORTFOLIO_100K).',
        ],
      },
      {
        id: 'ch1-2',
        title: '1.2 הגנה כפולה מפני ריצה מקבילה (Concurrency Guards)',
        paragraphs: [
          'כדי למנוע מצב שבו שתי הרצות כותבות במקביל לקובצי התיק ומשחיתות נתונים, המערכת מפעילה שתי שכבות נעילה עצמאיות:',
        ],
        numberedList: [
          'נעילה ברמת הענן של GitHub: בקובץ (.github/workflows/daily_quant_pipeline.yml) מוגדר בלוק concurrency תחת הקבוצה sirix-eod-prod עם cancel-in-progress: false. אם ריצה חדשה מוזנקת בזמן שריצה קודמת עדיין פועלת, GitHub אינו הורג את הריצה הפעילה באמצע כתיבת הנתונים, אלא מעמיד את הריצה החדשה בתור.',
          'נעילה ברמת מערכת ההפעלה (POSIX File Lock): בתוך הקוד (src/main.py -> QuantPipelineOrchestrator._acquire_pipeline_lock), בשלב 1 (Stage 1: LOCK_ACQUISITION) המנוע יוצר קובץ מנעול data/.eod_pipeline.lock ומפעיל עליו נעילה בלעדית שאינה חוסמת (fcntl.flock(..., LOCK_EX | LOCK_NB))[^6]. אם תהליך אחר כבר מחזיק במנעול, נזרקת מיד שגיאת PipelineConcurrencyError. בסיום הריצה בלוק finally קורא ל-(_release_pipeline_lock) ומשחרר את המנעול.',
        ],
      },
      {
        id: 'ch1-3',
        title: '1.3 קביעת תאריך המסחר (T_0) ושער לוח השנה של בורסת ניו-יורק (Market Calendar Gate)',
        paragraphs: [
          'הפונקציה (src/market_time.py -> resolve_t0_date) קובעת את תאריך הסליקה היומי (T_0)[^7]. אם מועבר לה אובייקט זמן ללא אזור זמן (Naive Datetime), היא זורקת ValueError. היא תמיד ממירה את השעה לאזור הזמן של ניו-יורק (ZoneInfo("America/New_York")) וגוזרת ממנו את התאריך.',
          'בשלב הבדיקה המקדימה (python -m src.main --check-market-calendar), הפונקציה (src/main.py -> is_nyse_trading_day) בודקת האם התאריך הוא יום מסחר פעיל בבורסת ניו-יורק באמצעות שרשרת גיבוי (Fallback)[^8] בת 3 שכבות:',
        ],
        numberedList: [
          'שכבה ראשונה: בדיקה מול ספריית לוחות הבורסה exchange_calendars (קוד בורסה XNYS).',
          'שכבה שנייה (גיבוי אוטומטי): מעבר לספריית pandas_market_calendars (לוח NYSE).',
          'שכבה שלישית (חישוב מתמטי פנימי עצמאי): הפעלת מנוע חגים מובנה (src/main.py -> get_nyse_holidays_for_year) המחשב מתמטית את כל חגי NYSE כולל אלגוריתם אסטרונומי לחישוב יום שישי הטוב (_compute_easter_sunday), חג ה-Juneteenth משנת 2022, וחוקי הזזת חגים מיום שבת לשישי או מראשון לשני (_observed_nyse_holiday). אם היום אינו יום מסחר, הפונקציה (evaluate_market_calendar_gate) רושמת SKIPPED_MARKET_CLOSED ומסיימת את הריצה בקוד יציאה תקין (0).',
        ],
      },
    ],
  },
  {
    id: 'chapter-2',
    numberLabel: 'פרק 2',
    title: 'בניית רשימת המניות ואיסוף נתוני שוק (Universe Resolution, Data Hygiene & Ingestion)',
    subtitle: 'גילוי מניות סחירות, סינון תעודות סל וקרנות, מנגנון גיבוי דו-ספקי ושומר פיצולי מניות',
    subSections: [
      {
        id: 'ch2-1',
        title: '2.1 משפך הנזילות הדינמי הדו-שלבי וסינון היגיינת מניות (Universe Hygiene)',
        paragraphs: [
          'ספק הנתונים הראשי Alpaca Markets בונה את יקום המניות[^9] הפעיל מחדש באמצעות הפונקציה (src/data_ingestion.py -> AlpacaDataProvider.discover_liquid_universe) בשני תתי-שלבים:',
        ],
        bullets: [
          'שלב 1A — סינון נכסים והסרת קרנות (GET /v2/assets): הפונקציה (_is_eligible_common_equity_asset) מוודאת שהנייר פעיל (status == "active" ו-tradable == True), נסחר בבורסה ראשית בלבד (NYSE, NASDAQ, AMEX, ARCA, BATS, IEXG — ללא מניות OTC), בעל סימול תקין (_is_valid_equity_symbol הפוסל כתבי אופציה, זכויות ומניות בכורה), ואינו מופיע בקובץ ההחרגות (config/excluded_tickers.txt) הנטען על ידי (load_excluded_tickers).',
          'מסנן היגיינה דטרמיניסטי לתעודות סל, קרנות כספיות וקרנות אג"ח (src/data_ingestion.py -> classify_excluded_instrument, is_excluded_non_equity_instrument): הקוד מסיר באופן מוחלט (1) תעודות סל (ETF) לפי שדות סוג נכס, מילות מפתח או שמות מנפיקי ETF בראש שם הנייר (iShares, ProShares, Direxion, SPDR, VanEck, WisdomTree, YieldMax, Invesco, Vanguard, Schwab, First Trust, ARK ועוד); (2) קרנות כספיות (MONEY_MARKET_FUND) לפי מונחי Money Market / Liquidity Fund / Cash Reserves או סימולים בני 5 אותיות המסתיימים ב-XX; (3) קרנות אג"ח והכנסה קבועה (BOND_FUND) כגון Treasury Bond, Corporate Bond, Municipal Bond, Fixed Income, Senior Loan, CLO, וקרנות Invesco BulletShares (כמו BSCQ, SHV). במקביל, הרשימה (_OPERATING_COMPANY_ISSUER_EXEMPTIONS) מגינה על מניות של חברות ניהול נכסים ציבוריות אמיתיות (כגון Invesco Ltd. - IVZ או BlackRock - BLK) כך שלא ייפסלו בטעות.',
          'שלב 1B — תמונת מצב וכיול ספי נזילות לפי ערוץ IEX מול SIP (GET /v2/stocks/snapshots): המערכת מושכת תמונות מצב במקבצים של 1,000 מניות (SNAPSHOT_CHUNK_SIZE = 1000). הפונקציה (_extract_snapshot_price_and_dollar_volume) לוקחת את המקסימום מבין המחזור הדולרי של היום והמחזור של אתמול max(dailyBar, prevDailyBar) כדי שהרצה באמצע יום מסחר לא תפסול מניות סחירות. הפונקציה (_resolve_liquidity_thresholds) דורשת מחיר >= $5.00, ומכיילת את ספי המחזור לפי הערוץ[^10]: בערוץ החינמי IEX (~2.5%-3% מנפח השוק) נדרש מחזור יומי >= $150,000 (שווה ערך לכ-$5M בשוק המאוחד), כאשר מניות מעל $1,000,000 ב-IEX משויכות ל-SP_400 ומניות בין $150K ל-$1M משויכות ל-RUT_2000. בערוץ SIP המאוחד נדרש מחזור >= $3,000,000 וסף החלוקה הוא $25,000,000.',
        ],
      },
      {
        id: 'ch2-2',
        title: '2.2 גיבוי ספקים אוטומטי (CompositeMarketDataProvider)',
        paragraphs: [
          'המחלקה (src/data_ingestion.py -> CompositeMarketDataProvider) עוטפת את AlpacaDataProvider כספק ראשי ואת YFinanceDataProvider כספק גיבוי. בכל תקלה בספק הראשי, המערכת עוברת אוטומטית לגיבוי ומסמנת active_provider_name = "yfinance".',
          'כאשר ספק הגיבוי בונה את רשימת מניות ה-Russell 2000 (src/data_ingestion.py -> YFinanceMarketDataProvider.fetch_iwm_holdings_from_stockanalysis), הוא שולף את אחזקות תעודת הסל IWM מנקודת הקצה המובנית של StockAnalysis (__data.json), או מטבלת ה-HTML, או ישירות מקובץ ה-CSV הרשמי של BlackRock iShares (IWM_holdings.csv), מעביר אותן דרך מסנן ההיגיינה, ואוכף מינימום קשיח של 1,500 מניות אמיתיות (MIN_RUT_2000_CONSTITUENTS = 1500).',
        ],
      },
      {
        id: 'ch2-3',
        title: '2.3 סנכרון חלון 500 הימים (Parquet Delta Sync) ושומר פיצולי המניות (t-1 Split Guard)',
        paragraphs: [
          'נתוני הנרות היומיים (OHLCV)[^11] נשמרים בקובצי Parquet[^12] מהירים תחת data/parquet/. המחלקות (DataIngestionPipeline.sync_universe_ohlcv) ו-(SmartSlidingWindowOrchestrator.sync_market_data_window) מחלקות את המניות לשתי קבוצות: מניה חדשה (Cold-Start Full Pull) מורידה 750 ימים קלנדריים (~500 ימי מסחר), ואילו מניה קיימת (Delta Rolling Pull)[^13] מורידה רק את 7 עד 10 הימים האחרונים.',
          'בעת מיזוג הנתונים בפונקציה (src/storage.py -> ParquetMarketDataRepository.upsert_ohlcv), מופעל שומר הפיצולים והדיבידנדים (t-1 Corporate Action & Split Guard)[^14]: המערכת משווה את מחיר הסגירה של אתמול (t-1) בקובץ המקומי מול מחיר הסגירה של אתמול שהגיע מהשרת:',
        ],
        formulas: [
          '|IncomingClose(t-1) - CachedClose(t-1)| / CachedClose(t-1) > Tolerance',
        ],
        bullets: [
          'אם זוהה פער שמעיד על פיצול מניה (Split) או התאמת דיבידנד, נזרקת התראת CorporateActionSplitDetectedError, קובץ ה-Parquet הישן נמחק אוטומטית, והמערכת מושכת מחדש את כל 500 ימי ההיסטוריה המתוקננים מהשרת.',
          'שער שלמות הסליקה (T_0 Settlement Completeness Gate): הפונקציה (src/main.py -> QuantPipelineOrchestrator._ingest_with_settlement_retry) דורשת שלפחות 98.0% מהמניות (MIN_T0_COVERAGE_RATIO = 0.98) יכילו נר סופי לתאריך T_0. אם הכיסוי נמוך מ-98%, היא ממתינה 10 דקות (600 שניות) ומנסה שוב עד 3 פעמים לפני עצירה יזומה עם SettlementDataDelayError.',
        ],
      },
    ],
  },
  {
    id: 'chapter-3',
    numberLabel: 'פרק 3',
    title: 'סינון ראשוני וחישוב אינדיקטורים טכניים (Screening Rules & Indicator Engine)',
    subtitle: 'מניעת הצצה לעתיד, מדדי התנודתיות והמומנטום של לופז דה פראדו וחוקי הפריצה לכל מדד',
    subSections: [
      {
        id: 'ch3-1',
        title: '3.1 יישור נקודת זמן (Point-in-Time) והאינדיקטורים הטכניים',
        paragraphs: [
          'בפונקציה (src/quant_engine.py -> FeatureEngineer.compute_indicators), כל הנתונים נחתכים באופן קשיח לתאריך הבדיקה (<= as_of_date) לפי עקרון Point-in-Time[^15], ומדד הייחוס (IWM, MDY, SPY) מיושר לתאריכי המניה באמצעות השלמה קדימה בלבד (ffill). שיאי 20 ו-15 הימים הקודמים מוזזים ביום אחד אחורה (high.shift(1).rolling(20).max()) לתוך HIGH_20_PREV ו-HIGH_15_PREV כדי למנוע הטיית הצצה לעתיד.',
        ],
        bullets: [
          'ממוצעים נעים פשוטים (SMA_20, SMA_50, SMA_200)[^16]: ב-SMA_200 מוגדר min_periods=120 כדי שמניות דינמיות עם 120 עד 199 ימי היסטוריה עדיין ייבדקו ולא ייפסלו על ערך חסר.',
          'נפח מסחר ממוצע (ADV_30, VOL_SMA_20, VOL_STD_20)[^17]: ממוצע מחזור 30 יום, וממוצע וסטיית תקן של 20 הימים הקודמים.',
          'טווח תנודתיות יומי ממוצע של ויילדר (ATR_14)[^18]: מחושב ב-(FeatureEngineer.compute_atr_14) כממוצע מעריכי (alpha=1/14) של הטווח האמיתי היומי (True Range).',
          'שלושת המדדים היציבים של לופז דה פראדו: (1) מומנטום מתוקנן לתנודתיות (M_vol_adj)[^19]; (2) ציון תקן של מחזור המסחר (V_zscore)[^20]; (3) חוזק יחסי מול מדד הייחוס ב-60 יום (RS_60_ratio ו-RS_norm)[^21].',
        ],
        formulas: [
          'M_vol_adj = (Close_t - Close_{t-20}) / (ATR_14 * sqrt(20))',
          'V_zscore = (Volume_t - VOL_SMA_20) / VOL_STD_20',
          'RS_60_ratio = (Close_t / Close_{t-60}) / (Bench_t / Bench_{t-60})',
        ],
      },
      {
        id: 'ch3-2',
        title: '3.2 שער הנזילות ומנטרל מרווחי הסרק של אחרי המסחר',
        paragraphs: [
          'הפונקציה (src/quant_engine.py -> PrimaryScreeningEngine._evaluate_liquidity_gate_detail) אוכפת מינימום 120 נרות היסטוריה, מחיר סגירה >= $5.00, ונפח מסחר יומי ממוצע ADV_30 (שמוכפל אוטומטית במקדם 0.03 דרך _resolve_effective_min_adv_30d כאשר המערכת רצה על ערוץ IEX החינמי של Alpaca).',
          'בבדיקת מרווח הקנייה-מכירה היחסי (Relative Spread Gate)[^22], הקוד כולל מנגנון הגנה חכם מפני ציטוטי סרק של אחרי שעות המסחר: אם המרווח המדווח בלילה רחב מהסף (0.8% ב-RUT_2000 או 0.6% ב-SP_400), אך המחזור הדולרי היומי הממוצע של המניה (Close * ADV_30) מוכיח שמדובר במניה מוסדית סחירה מאוד (>= $150,000 ב-IEX או >= $5,000,000 ב-SIP), הקוד מאפס את עיוות הציטוט (effective_spread = 0.0) ואינו פוסל את המניה.',
        ],
      },
      {
        id: 'ch3-3',
        title: '3.3 חוקי הסינון המותאמים לכל מדד (_evaluate_index_pipeline_detail)',
        paragraphs: [
          'מניה שעברה את שער הנזילות נבדקת מול תנאי המשטר והפריצה של המדד שלה:',
        ],
        bullets: [
          'מניות קטנות — Russell 2000 (RUT_2000 / SMALL_CAP, מול IWM): דרישה ל-Close > SMA_200 וגם Close > SMA_50; מומנטום M_vol_adj >= 0.35; חוזק יחסי RS_60_ratio > 1.00 או RS_norm > 0.0; טריגר פריצה Close >= HIGH_20_PREV * 0.985 (או מגמת המשכיות Close > SMA_20 > SMA_50 עם M_vol_adj >= 0.60); ואישור מחזור Volume >= 1.25 * VOL_SMA_20 (או V_zscore >= 0.25).',
          'מניות בינוניות — S&P MidCap 400 (SP_400 / MID_CAP, מול MDY): דרישה ל-Close > SMA_200; מבנה ממוצעים SMA_20 > SMA_50; חוזק יחסי מול MDY; טריגר משולב של פריצת שיא 15 יום (Close >= HIGH_15_PREV * 0.99) או נסיגה בריאה לממוצע 20 יום (Low <= SMA_20 * 1.02 עם סגירה מעל SMA_20) או המשכיות (M_vol_adj >= 0.45); ואישור מחזור Volume >= 1.20 * VOL_SMA_20 (או V_zscore >= 0.15).',
        ],
      },
    ],
  },
  {
    id: 'chapter-4',
    numberLabel: 'פרק 4',
    title: 'דירוג, סינון-על וניהול סיכונים לכניסה (Scoring, Meta-Labeling & Position Sizing)',
    subtitle: 'ציון ה-CDF המשוקלל, סימולציית 500 הימים אחורה וחישוב כמות המניות לפי שוויון תנודתיות',
    subSections: [
      {
        id: 'ch4-1',
        title: '4.1 דירוג יחסי וחישוב הציון הראשוני (Primary Score 0–100)',
        paragraphs: [
          'בפונקציה (src/quant_engine.py -> PrimaryScreeningEngine.screen_index_universe), כל המניות שעברו את הסינון עוברות קיטום קצוות קיצוניים באחוזונים 5% ו-95% (Winsorization)[^23] ותקנון לציון תקן (_winsorize_and_zscore). לאחר מכן מחושב הציון המשוקלל לפי משקולות המדד ב-(config/index_registry.json) — 45% מומנטום, 30% מחזור מסחר, ו-25% חוזק יחסי — ומומר דרך פונקציית ההתפלגות הנורמלית המצטברת (_normal_cdf_score)[^24] לציון בין 0 ל-100. 15 המניות המובילות בכל מדד (top_n = 15) עולות לשלב הבא.',
        ],
        formulas: [
          'Z_comp = 0.45 * Z_Momentum + 0.30 * Z_Volume + 0.25 * Z_RelativeStrength',
          'PrimaryScore = round(50.0 * (1.0 + erf(Z_comp / sqrt(2.0))), 2)',
        ],
      },
      {
        id: 'ch4-2',
        title: '4.2 סינון-על היסטורי: מנוע ה-Meta-Labeling (500 ימים אחורה)',
        paragraphs: [
          'במחלקה (src/quant_engine.py -> MetaLabelingBacktestEngine.evaluate_candidate), המערכת מיישמת את שיטת ה-Meta-Labeling[^25]: הפונקציה (_simulate_historical_triple_barrier_trades) מריצה סימולציה על היסטוריית המניה (עד 500 ימי מסחר אחורה, ללא חפיפה בין עסקאות) ובודקת מה עלה בגורלן של פריצות עבר באותה מניה תחת חוקי שלושת הגבולות. כל עסקת עבר נמדדת ביחידות סיכון (R-Multiple)[^26].',
        ],
        bullets: [
          'תנאי הסף לאישור העסקה (is_approved = True): נדרשים לפחות 3 טריידים היסטוריים (MIN_HISTORICAL_TRADES = 3), תוחלת רווח ממוצעת חיובית (historical_ev_r_multiple > 0.0), ואחוז הצלחה היסטורי של לפחות 52% (historical_win_rate >= 0.52). אם אחד התנאים נכשל — מוטל על המניה וטו (REJECTED_META_LABELING).',
          'חישוב מקדם השכנוע (Meta-Conviction Scalar): מניה מאושרת מקבלת מקדם שכנוע בין 0.50 ל-1.25 הקובע כמה סיכון יוקצה לה:',
        ],
        formulas: [
          'phi_meta = clip(0.50 + 0.35 * min(EV_R, 1.5) + 0.225 * (PrimaryScore / 100.0), 0.50, 1.25)',
        ],
      },
      {
        id: 'ch4-3',
        title: '4.3 תקרת חום התיק (6%) וחישוב כמות המניות (Volatility-Parity Position Sizing)',
        paragraphs: [
          'בפונקציה (src/quant_engine.py -> TenantPortfolioReconciler.allocate_new_signals), המועמדות המאושרות ממוינות לפי (phi_meta * PrimaryScore). לפני כל קנייה נבדקים שלושה שערי בטיחות: (1) המניה אינה מוחזקת כבר בתיק; (2) מספר הפוזיציות הפתוחות קטן מ-10 (max_concurrent_positions = 10); (3) תקרת חום התיק (Portfolio Heat)[^27] — סך הסיכון הפתוח של כל הפוזיציות יחד אינו עולה על 6.0% משווי התיק (max_portfolio_heat_pct = 0.06).',
          'כמות המניות לקנייה מחושבת בשיטת שוויון תנודתיות (Volatility-Parity)[^28] עם סיכון בסיסי של 1.0% מהתיק לעסקה (base_risk_per_trade_pct = 0.01) מוכפל במקדם השכנוע, וללא מינוף:',
        ],
        formulas: [
          'TargetRisk($) = min(TotalEquity * 0.01 * phi_meta, RemainingPortfolioHeat($))',
          'RiskPerShare($) = EntryPrice - InitialStopPrice = k_stop_atr * ATR_14',
          'Shares = min(floor(TargetRisk($) / RiskPerShare($)), floor(CashBalance($) / EntryPrice))',
        ],
      },
    ],
  },
  {
    id: 'chapter-5',
    numberLabel: 'פרק 5',
    title: 'ניהול פוזיציות פתוחות וכללי יציאה (Triple-Barrier & Chandelier Ratchet Management)',
    subtitle: 'בדיקת שלושת הגבולות היומית ומנגנון הראצ׳ט החד-כיווני שנועל רווחים',
    subSections: [
      {
        id: 'ch5-1',
        title: '5.1 מודל שלושת הגבולות (The Triple-Barrier Method)',
        paragraphs: [
          'בכל ערב, לפני חיפוש קניות חדשות, הפונקציה (src/quant_engine.py -> TenantPortfolioReconciler.reconcile_open_positions) בודקת את כל הפוזיציות הפתוחות בתיק מול שלושת הגבולות[^29] לפי סדר עדיפויות שמרני (סטופ-לוס נבדק תמיד ראשון):',
        ],
        table: {
          headers: [
            'סוג הגבול',
            'נוסחת קביעה בכניסה',
            'תנאי הפעלה בבדיקה היומית',
            'מחיר ביצוע היציאה',
            'קוד סיבת יציאה',
          ],
          rows: [
            [
              '1. גבול תחתון (Lower Barrier / Stop-Loss)',
              'EntryPrice - k_stop * ATR_14 (2.0 ATR ב-RUT, 1.75 ATR ב-SP400)',
              'Low_t <= trailing_stop_price',
              'min(Open_t, trailing_stop_price)',
              'LOWER_BARRIER_SL (CHANDELIER_STOP)',
            ],
            [
              '2. גבול עליון (Upper Barrier / Take-Profit)',
              'EntryPrice + k_profit * ATR_14 (4.0 ATR ב-RUT, 3.5 ATR ב-SP400)',
              'High_t >= take_profit_price',
              'max(Open_t, take_profit_price)',
              'UPPER_BARRIER_TP (TAKE_PROFIT)',
            ],
            [
              '3. גבול אנכי (Vertical Barrier / Time-Stop)',
              'max_holding_bars = 14 ימי מסחר',
              '(bars_held + 1) >= 14',
              'Close_t (מחיר סגירה ביום ה-14)',
              'VERTICAL_BARRIER_TIME (TIME_BARRIER)',
            ],
          ],
        },
      },
      {
        id: 'ch5-2',
        title: '5.2 מנגנון הראצ׳ט של סטופ השנדליר (Chandelier Ratchet Trailing Stop)',
        paragraphs: [
          'אם הפוזיציה לא פגעה באף גבול היום, מופעלת עליה הפונקציה (src/schemas.py -> TripleBarrierPositionSchema.ratchet_trailing_stop) המיישמת את סטופ השנדליר הנגרר[^30]:',
        ],
        formulas: [
          'HighestHigh_t = max(HighestHigh_{t-1}, High_t)',
          'CandidateStop_t = HighestHigh_t - k_trail * ATR_{14,t}',
          'TrailingStop_t = max(TrailingStop_{t-1}, CandidateStop_t)',
        ],
        bullets: [
          'חוק הראצ׳ט החד-כיווני: רצפת ההגנה יכולה רק לעלות ולעולם אינה יורדת. ברגע שהסטופ הנגרר עולה מעל מחיר הכניסה המקורי, הסיכון הפתוח של העסקה על קרן התיק הופך ל-0 דולר.',
          'שמירה על אידמפוטנטיות (Idempotency)[^31]: אם תאריך הבדיקה כבר עודכן (as_of_date <= pos.last_updated_date), הפונקציה מדלגת על הפוזיציה כדי שהרצה חוזרת באותו יום לעולם לא תקדם את מונה הימים (bars_held) פעמיים.',
        ],
      },
    ],
  },
  {
    id: 'chapter-6',
    numberLabel: 'פרק 6',
    title: 'שמירת מצב, סנכרון ענן וממשק המשתמש (Atomic State Persistence, GCS, Cloud Run & PWA)',
    subtitle: 'כתיבה אטומית לדיסק ולענן, טבלת הבקרה היומית (CSV), ניהול תקופות (Epochs) וחישוב TWR',
    subSections: [
      {
        id: 'ch6-1',
        title: '6.1 כתיבה אטומית וקובצי הפלט היומיים',
        paragraphs: [
          'כל שמירת קובץ במערכת — דרך (src/storage.py -> JsonPortfolioStateRepository.save_state) ו-(src/main.py -> atomic_write_json) — מתבצעת בשיטת כתיבה אטומית (Atomic Write)[^32] לאחר אימות סכמות Pydantic v2[^33]: כתיבה לקובץ זמני (.tmp), צריבה פיזית לדיסק (os.fsync), יצירת גיבוי דור קודם (.bak) והחלפה אטומית (os.replace).',
        ],
        bullets: [
          'data/virtual_portfolio.json (ועותק ב-data/state/virtual_portfolio.json): ספר התיק המלא, יתרת המזומן, הפוזיציות הפתוחות ויומן העסקאות הסגורות.',
          'data/eod_heartbeat.json: דופק המערכת, ספק הנתונים הפעיל, חום התיק ומספרי משפך הסריקה היומי.',
          'data/state/latest_screening_audit.csv: טבלת בקרה מלאה המיוצרת על ידי (src/quant_engine.py -> save_screening_audit_csv) ומתעדת כל מניה שנסרקה היום, כל מדדיה והסיבה המדויקת לקבלתה או לדחייתה.',
          'ארבעת חוזי הדשבורד (src/api_exporter.py -> SirixCloudExporter.export_all): מייצרים עבור המשתמש את portfolio_state.json, positions_detail.json (כולל 7 נרות אחרונים ohlc_7d), audit_log.json ו-scan_rejections.json.',
        ],
      },
      {
        id: 'ch6-2',
        title: '6.2 סנכרון Google Cloud Storage (GCS), שרת Cloud Run ותקופות תיק (Epochs & TWR)',
        paragraphs: [
          'המערכת מסנכרנת את כל קובצי המצב מול דלי אחסון ב-Google Cloud Storage (GCS)[^34] באמצעות הזדהות מאובטחת ללא מפתחות קבועים (Workload Identity Federation)[^35]. כל קובץ מועלה אטומית ב-(src/storage.py -> GCSStateManager.write_json_atomic) עם כותרת Cache-Control: no-cache, no-store, must-revalidate, max-age=0.',
          'הקובץ (src/api.py) מפעיל שרת FastAPI[^36] על Google Cloud Run[^37] המשרת את אפליקציית הדשבורד (PWA)[^38]. בסיום הריצה היומית נשלחת קריאת Webhook פנימית לכתובת /api/internal/trigger-eod המנקה מיידית את זיכרון המטמון בשרת.',
          'בעת איפוס תיק יזום ל-100,000$ ב-(src/api.py -> execute_portfolio_reset), המערכת מגבה את המצב הקודם ב-GCS, פותחת תקופה חדשה (Epoch) ב-state/portfolio_epochs.json, ומשרשרת את התשואה ההיסטורית הרציפה בשיטת Time-Weighted Return (TWR)[^39] דרך (_compute_chained_twr_pct) בקובץ state/equity_history.json.',
        ],
      },
    ],
  },
  {
    id: 'chapter-7',
    numberLabel: 'פרק 7',
    title: 'דיווחים, התראות ואבטחת מידע (Telegram Telemetry, Circuit Breakers & Secrets Hygiene)',
    subtitle: 'דו"ח המנהלים היומי בטלגרם, הצפנת Argon2id ומסנן הסתרת סודות אוטומטי ביומנים',
    subSections: [
      {
        id: 'ch7-1',
        title: '7.1 דו"ח המנהלים היומי בטלגרם (TelegramNotifier)',
        paragraphs: [
          'בשלב 6 (Stage 6: TELEMETRY_AND_HEARTBEAT), המחלקה (src/notifier.py -> TelegramNotifier) שולחת דו"ח HTML מפורט לטלגרם. השליחה מתבצעת רק לאחר שמירת התיק ועטופה במנגנון Non-Blocking כדי שתקלת תקשורת בטלגרם לעולם לא תפגע בתיק השמור.',
          'הדו"ח כולל את תאריך הסליקה, חיווי מעבר לספק גיבוי אם התרחש ([DATA FAILOVER: YFINANCE]), מספרי משפך הסריקה, שווי התיק וחום התיק, פירוט מלא של עסקאות שנפתחו ונסגרו היום, ורשימת מעקב של אותות מאושרים ומוטלי-וטו. הודעות ארוכות מ-4,000 תווים מפוצלות אוטומטית ב-(_chunk_html_message). במקרה של תקלה קריטית בצינור, נשלחת התראת חירום דרך (dispatch_critical_alert).',
        ],
      },
      {
        id: 'ch7-2',
        title: '7.2 אבטחת מידע, אימות Argon2id ומסנן הסתרת סודות (SecretRedactingFilter)',
        paragraphs: [
          'בקובץ (src/security.py), אימות סיסמאות מתבצע באמצעות אלגוריתם Argon2id[^40] (כולל בדיקת דמה _DUMMY_ARGON2ID_HASH למניעת התקפות תזמון והגבלת קצב ניסיונות כניסה ב-LoginRateLimiter), והנפקת אסימוני JWT[^41] החתומים ב-HS256 בתוך עוגיות HttpOnly מאובטחות עם הגנת CSRF.',
          'בקובץ (src/config.py -> SecretRedactingFilter), כל שורת לוג עוברת סינון בזמן אמת המחליף כל מפתח API או טוקן טלגרם במחרוזת ***REDACTED*** כך שסודות לעולם אינם דולפים ליומני הריצה.',
        ],
      },
    ],
  },
  {
    id: 'appendix',
    numberLabel: 'נספח',
    title: 'מנגנוני הגנה נוספים שהוטמעו בקוד ופתרון תקלות מהיר',
    subtitle: 'ריכוז שומרי הסף השקטים בקוד ומדריך אבחון לתרחישי תפעול נפוצים',
    subSections: [
      {
        id: 'app-1',
        title: 'א. טבלת שומרי הסף השקטים שהוטמעו בקוד',
        paragraphs: [
          'הטבלה הבאה מרכזת את מנגנוני ההגנה הפנימיים שהוטמעו בקוד המערכת כדי למנוע תקלות שוק ונתונים:',
        ],
        table: {
          headers: ['מנגנון ההגנה', 'מיקום מדויק בקוד', 'מה הוא מונע בפועל?'],
          rows: [
            [
              'בחירת הנר השלם ביותר max(dailyBar, prevDailyBar)',
              'src/data_ingestion.py -> AlpacaDataProvider._extract_snapshot_price_and_dollar_volume',
              'מונע פסילת מניות נזילות כאשר מפעילים הרצה ידנית באמצע יום המסחר בארה"ב.',
            ],
            [
              'מנטרל מרווחי סרק של אחרי המסחר (After-Hours Spread Sanitizer)',
              'src/quant_engine.py -> PrimaryScreeningEngine._evaluate_liquidity_gate_detail',
              'מונע פסילת מניות מוסדיות סחירות שבשעה 21:47 UTC מציגות מרווח קנייה-מכירה רחב בגלל ציטוטי סרק של אחרי המסחר.',
            ],
            [
              'כיול אוטומטי בין ערוץ IEX החינמי לערוץ SIP',
              'src/data_ingestion.py -> _resolve_liquidity_thresholds & src/quant_engine.py -> _resolve_effective_min_adv_30d',
              'מתאים אוטומטית את ספי המחזור הדולרי וממוצע המניות היומי (ADV_30 * 0.03) ליחס הנפח של בורסת IEX (~3% מהשוק).',
            ],
            [
              'שמירת סטטוס קנייה בין תיקים (Multi-Tenant Audit Preservation)',
              'src/quant_engine.py -> TenantPortfolioReconciler.allocate_new_signals',
              'מונע מתיק משני לדרוס בקובץ ה-CSV את הסטטוס EXECUTED_BUY של מניה שנרכשה בתיק הראשי.',
            ],
            [
              'גמישות היסטוריית ממוצע 200 יום (SMA_200 min_periods=120)',
              'src/quant_engine.py -> FeatureEngineer.compute_indicators',
              'מאפשר למניות עם 120 עד 199 ימי היסטוריה במאגר להיסרק ולהיבדק ב-Meta-Labeling.',
            ],
          ],
        },
      },
      {
        id: 'app-2',
        title: 'ב. פתרון תקלות מהיר (Quick Troubleshooting)',
        paragraphs: [
          'תרחישים נפוצים וכיצד לאבחן אותם מתוך קובצי הבקרה של המערכת:',
        ],
        numberedList: [
          'המערכת רצה היום אך לא שלחה הודעה לטלגרם ולא עדכנה את התאריך: בדוק אם היום היה חג בבורסת ניו-יורק או סוף שבוע. ביומן תופיע השורה SKIPPED_MARKET_CLOSED (is_trading_day=false). זוהי התנהגות תקינה לחלוטין.',
          'המערכת מצאה מניות שעברו סינון ראשוני (Primary Passed > 0) אך לא פתחה עסקאות חדשות (Opened = 0): פתח את הקובץ data/state/latest_screening_audit.csv ובדוק את העמודות decision_status ו-rejection_reason — שם מופיע ההסבר המדויק לכל מניה (האם נפסלה בווטו של Meta-Labeling או בגלל תקרת חום תיק / מתג השבתה).',
          'התקבלה התראת FAILED_DATA_DELAY (SettlementDataDelayError): ספק הנתונים טרם סיים לסלוק 98% ממחירי הסגירה של היום גם לאחר 3 ניסיונות בהפרש של 10 דקות. המערכת עצרה בכוונה כדי לא לסחור על נתונים חסרים. ניתן להפעיל הרצה ידנית (workflow_dispatch) מאוחר יותר.',
        ],
      },
    ],
  },
];

export const GUIDE_FOOTNOTES: GuideFootnote[] = [
  {
    id: 1,
    term: 'מסחר סווינג (Swing Trading)',
    explanation: 'סגנון מסחר שבו קונים מניה ומחזיקים אותה למשך מספר ימים עד שבועיים-שלושה כדי לתפוס גל של עלייה במחיר.',
    analogy: 'כמו גולש גלים שמזהה גל חזק שנבנה, רוכב עליו כמה דקות עד שהוא ממצה את הכוח שלו, ויורד לחוף.',
  },
  {
    id: 2,
    term: 'תיק וירטואלי / תיק צל (Shadow Portfolio)',
    explanation: 'תיק השקעות שמנוהל עם כסף מדומה (100,000 דולר התחלתיים) אך פועל על נתוני אמת של הבורסה בזמן אמת ולפי כל חוקי המזומן וההחלקות.',
    analogy: 'כמו סימולטור טיסה מתקדם שבו הטייס מתמודד עם תנאי טיסה אמיתיים לחלוטין בלי לסכן מטוס אמיתי.',
  },
  {
    id: 3,
    term: 'אפס התערבות ידנית (Zero-Override)',
    explanation: 'כלל ברזל שבו בני אדם אינם מתערבים בהחלטות הבודדות של האלגוריתם (לא מבטלים סטופ-לוס ולא מאלצים קנייה של מניה שנפסלה).',
    analogy: 'כמו טייס אוטומטי בנחיתת מכשירים בערפל — הטייס האנושי קובע מראש את כללי הבטיחות, אך לא מושך בהגה מתוך תחושת בטן רגעית.',
  },
  {
    id: 4,
    term: 'מתג השבתה (Kill-Switch)',
    explanation: 'כפתור בטיחות שמאפשר למפעיל לעצור מיידית כל קנייה של מניות חדשות, בזמן שהמערכת ממשיכה להגן על המניות שכבר בתיק ולסגור אותן ביעד או בסטופ.',
    analogy: 'כמו סגירת מחסום הכניסה לחניון מלא — מכוניות חדשות לא נכנסות, אבל המכוניות שכבר בפנים ממשיכות להתנהל ולצאת כרגיל.',
  },
  {
    id: 5,
    term: 'שעון עולמי מתואם (UTC)',
    explanation: 'שעון אחיד לכל השרתים בעולם שאינו מושפע משעון קיץ או חורף מקומי. השעה 21:47 UTC היא כ-47 דקות לאחר נעילת הבורסה בניו-יורק.',
  },
  {
    id: 6,
    term: 'נעילת קובץ ברמת מערכת ההפעלה (POSIX File Lock / flock)',
    explanation: 'מנגנון שבו תוכנה נועלת קובץ כדי שאף תהליך אחר לא יוכל לכתוב אליו במקביל.',
    analogy: 'כמו מנעול "תפוס / פנוי" בדלת — כל עוד התהליך הראשון בפנים, תהליך שני לא יכול להיכנס בטעות.',
  },
  {
    id: 7,
    term: 'תאריך הסליקה היומי (T_0)',
    explanation: 'יום המסחר הנוכחי שעליו המערכת מבצעת את החישובים לאחר סגירת הבורסה (לעומת t-1 שהוא יום המסחר של אתמול).',
  },
  {
    id: 8,
    term: 'מנגנון גיבוי אוטומטי (Fallback)',
    explanation: 'תוכנית מגירה אוטומטית שמופעלת מעצמה ברגע שהמערכת הראשית נתקלת בתקלה.',
    analogy: 'כמו גנרטור חירום בבית חולים שנדלק אוטומטית ברגע שיש הפסקת חשמל.',
  },
  {
    id: 9,
    term: 'יקום המניות (Universe)',
    explanation: 'קבוצת כל המניות החוקיות והסחירות שהאלגוריתם מרשה לעצמו לסרוק ולבחור מתוכן.',
    analogy: 'כמו רשימת הספקים המאושרים של מפעל — המפעל ירכוש חומרי גלם רק מספקים שעברו בדיקת איכות ראשונית.',
  },
  {
    id: 10,
    term: 'ערוצי נתוני בורסה (IEX מול SIP)',
    explanation: 'SIP הוא הצינור המאוחד שמחבר 100% מנפח המסחר מכל הבורסות בארה"ב (בתשלום). IEX היא בורסה ספציפית המספקת נתונים בחינם ודרכה עוברים כ-2.5% עד 3% מהעסקאות בארה"ב.',
  },
  {
    id: 11,
    term: 'נתוני נר יומי (OHLCV — Open, High, Low, Close, Volume)',
    explanation: 'חמשת המספרים שמסכמים יום מסחר של מניה: מחיר פתיחה, מחיר גבוה יומי, מחיר נמוך יומי, מחיר סגירה, ונפח המניות שנסחרו.',
  },
  {
    id: 12,
    term: 'פורמט אחסון טבלאי (Parquet)',
    explanation: 'קובץ נתונים דחוס ומהיר במיוחד המיועד למערכות מידע כמותיות.',
    analogy: 'כמו ארון מסודר למגירות דחוסות לפי סוג הפריט, שאפשר לשלוף ממנו מידע פי 20 מהר יותר מאשר מקובץ טקסט רגיל.',
  },
  {
    id: 13,
    term: 'סנכרון דלתא (Delta Sync)',
    explanation: 'הורדה של הנתונים החדשים שהשתנו בלבד (7-10 הימים האחרונים) במקום להוריד את כל 500 הימים מחדש בכל ערב.',
  },
  {
    id: 14,
    term: 'פעולה תאגידית ופיצול מניה (Corporate Action / Stock Split Adjustment)',
    explanation: 'כאשר חברה מפצלת מניה או מחלקת דיבידנד, כל מחירי העבר שלה מתעדכנים רטרואקטיבית כדי שהגרף לא יציג קפיצה או התרסקות מדומה.',
  },
  {
    id: 15,
    term: 'נתונים בנקודת זמן מדויקת (Point-in-Time / Look-Ahead Prevention)',
    explanation: 'הקפדה על כך שבכל תאריך בעבר, האלגוריתם רואה אך ורק את המידע שהיה זמין באותו רגע, בלי להציץ לנתונים מהיום שלמחרת.',
  },
  {
    id: 16,
    term: 'ממוצע נע פשוט (SMA — Simple Moving Average)',
    explanation: 'המחיר הממוצע של המניה ב-20, 50 או 200 ימי המסחר האחרונים, המשמש לזיהוי כיוון המגמה.',
  },
  {
    id: 17,
    term: 'מחזור מסחר יומי ממוצע (ADV_30 — 30-Day Average Daily Volume)',
    explanation: 'כמות המניות הממוצעת שנסחרת ביום אחד על פני 30 ימי המסחר האחרונים.',
  },
  {
    id: 18,
    term: 'טווח תנודתיות יומי ממוצע (ATR_14 — Average True Range)',
    explanation: 'מדד ויילדר הבודק בכמה דולרים מניה זזה בממוצע ביום אחד ב-14 הימים האחרונים.',
    analogy: 'כמו מד גובה הגלים בים — אומר לאלגוריתם כמה המניה תנודתית כדי לדעת באיזה מרחק להציב את רשת הביטחון.',
  },
  {
    id: 19,
    term: 'מומנטום מתוקנן לתנודתיות (Volatility-Adjusted Momentum)',
    explanation: 'בדיקת עוצמת העלייה של מניה ב-20 יום ביחס לתנודתיות הרגילה שלה (ATR), כך שעלייה יציבה מקבלת ציון גבוה יותר מקפיצה אקראית.',
  },
  {
    id: 20,
    term: 'ציון תקן (Z-Score)',
    explanation: 'מספר המודד בכמה סטיות תקן נתון מסוים (כמו מחזור המסחר של היום) גבוה או נמוך מהממוצע הרגיל שלו.',
  },
  {
    id: 21,
    term: 'חוזק יחסי מול מדד הייחוס (Relative Strength)',
    explanation: 'השוואת תשואת המניה ב-60 הימים האחרונים מול תשואת מדד הייחוס שלה (IWM או MDY).',
  },
  {
    id: 22,
    term: 'מרווח קנייה-מכירה יחסי (Relative Bid-Ask Spread)',
    explanation: 'הפער באחוזים בין מחיר הקונה למחיר המוכר בבורסה. מרווח קטן מעיד על סחירות גבוהה ועלות חיכוך נמוכה.',
  },
  {
    id: 23,
    term: 'קיטום ערכים קיצוניים (Winsorization)',
    explanation: 'קטימת 5% הערכים הקיצוניים ביותר מכל צד לפני חישוב ממוצע וסטיית תקן.',
    analogy: 'כמו באולימפיאדה, שבה מורידים את הציון הגבוה ביותר והנמוך ביותר של השופטים כדי ששופט קיצוני אחד לא יעוות את הציון.',
  },
  {
    id: 24,
    term: 'התפלגות נורמלית מצטברת (Normal CDF)',
    explanation: 'פונקציה מתמטית הממירה ציוני תקן לסולם אחיד וברור בין 0 ל-100.',
  },
  {
    id: 25,
    term: 'סינון-על היסטורי (Meta-Labeling)',
    explanation: 'שלב בקרה שבו מודל שני מריץ סימולציה של 500 ימים אחורה על המניה כדי לבדוק אם איתותי הפריצה של המודל הראשוני באמת הרוויחו עליה כסף בעבר.',
    analogy: 'כמו מנהל קבוצה שבודק את סטטיסטיקת הקליעות של שחקן ב-50 המשחקים האחרונים לפני שהוא מחליט אם להחתים אותו.',
  },
  {
    id: 26,
    term: 'מכפיל סיכון (R-Multiple)',
    explanation: 'מדידת הרווח או ההפסד בעסקה ביחס לסיכון ההתחלתי שנלקח בה (למשל: סיכנו 500$ והרווחנו 1,000$ = רווח של +2R).',
  },
  {
    id: 27,
    term: 'חום התיק (Portfolio Heat)',
    explanation: 'אחוז ההון הכולל בתיק שנמצא כרגע בסיכון אם כל הפוזיציות הפתוחות ירדו בו-זמנית עד לרצפת הסטופ-לוס שלהן (מוגבל ל-6.0% מהתיק).',
  },
  {
    id: 28,
    term: 'קביעת גודל פוזיציה לפי שוויון תנודתיות (Volatility-Parity Position Sizing)',
    explanation: 'קניית כמות קטנה יותר ממניה תנודתית וכמות גדולה יותר ממניה יציבה, כך שכל עסקה מסכנת אחוז זהה מהתיק (~1%).',
  },
  {
    id: 29,
    term: 'שיטת שלושת הגבולות (Triple-Barrier Method)',
    explanation: 'תחימת כל עסקה בשלושה גבולות יציאה אוטומטיים: רצפת סטופ-לוס, תקרת יעד רווח, וקיר זמן של 14 ימי מסחר.',
  },
  {
    id: 30,
    term: 'סטופ שנדליר עם מנגנון ראצ׳ט (Chandelier Ratchet Stop)',
    explanation: 'רצפת הגנה הנתלית במרחק של כפולת ATR מתחת לשיא הגבוה ביותר שהמניה הגיעה אליו מאז הקנייה, ויכולה רק לעלות.',
    analogy: 'כמו מטפס הרים שנועץ יתד אבטחה בסלע בכל כמה מטרים שהוא מטפס — אם הוא מחליק, הוא נעצר ביתד האחרונה.',
  },
  {
    id: 31,
    term: 'אידמפוטנטיות (Idempotency)',
    explanation: 'תכונה המבטיחה שהפעלת אותה ריצה פעמיים על אותו תאריך תניב בדיוק אותה תוצאה ולא תקדם מונים פעמיים.',
  },
  {
    id: 32,
    term: 'כתיבה אטומית (Atomic Write)',
    explanation: 'שמירת קובץ דרך קובץ זמני והחלפתו המיידית בפעולה אחת, כך שהקובץ לעולם לא יישאר חצי-כתוב או משובש.',
  },
  {
    id: 33,
    term: 'אימות חוזי נתונים (Pydantic v2 Schema Validation)',
    explanation: 'בדיקה אוטומטית קשיחה של כל שדה ומספר לפני שמירתו כדי למנוע מנתונים פגומים להיכנס למערכת.',
  },
  {
    id: 34,
    term: 'אחסון ענן (Google Cloud Storage / GCS)',
    explanation: 'שירות אחסון הקבצים המאובטח בענן של גוגל שבו נשמרים קובצי מצב התיק של המערכת.',
  },
  {
    id: 35,
    term: 'אימות זהות ללא מפתחות קבועים (Workload Identity Federation)',
    explanation: 'חיבור מאובטח בין GitHub Actions לענן של גוגל באמצעות טוקן זמני ללא צורך בשמירת סיסמאות קבועות.',
  },
  {
    id: 36,
    term: 'שרת FastAPI',
    explanation: 'מסגרת תוכנה מהירה בפייתון המפעילה את שרת ה-API של המערכת (src/api.py).',
  },
  {
    id: 37,
    term: 'שירות Google Cloud Run',
    explanation: 'פלטפורמת ענן של גוגל המריצה את שרת ה-API של המערכת במכולה מאובטחת.',
  },
  {
    id: 38,
    term: 'אפליקציית ווב מתקדמת (PWA — Progressive Web App)',
    explanation: 'אפליקציית הדשבורד של המשתמש שניתנת להתקנה בטלפון או במחשב.',
  },
  {
    id: 39,
    term: 'תקופות תיק ותשואה משוקללת-זמן (Epochs & Time-Weighted Return / TWR)',
    explanation: 'שרשור מתמטי של אחוזי התשואה היומיים בין תקופות איפוס שונות, כך שמדידת ביצועי האלגוריתם לאורך זמן נשארת רציפה ומדויקת.',
  },
  {
    id: 40,
    term: 'אלגוריתם גיבוב סיסמאות (Argon2id)',
    explanation: 'התקן המודרני החזק ביותר להצפנה חד-כיוונית של סיסמאות מפני פיצוח.',
  },
  {
    id: 41,
    term: 'אסימון גישה חתום (JWT — JSON Web Token)',
    explanation: 'תעודת זהות דיגיטלית חתומה וזמנית המונפקת למשתמש לאחר התחברות מוצלחת.',
  },
];
