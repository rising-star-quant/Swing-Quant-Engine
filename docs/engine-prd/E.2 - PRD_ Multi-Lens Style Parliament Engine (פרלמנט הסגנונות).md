# **E.2 \- PRD: מנוע פרלמנט הסגנונות (Multi-Lens Style Parliament Engine)**

**מערכת:** SIRIX (Autonomous Quantitative Swing-Trading Engine)  
**גרסת מסמך:** 1.0 (Extension E.2)  
**תאריך:** דצמבר 2026  
**מסמכי אב מקושרים:** Step B.3 (Schemas), Step C.2 (Quant Engine), E.1 (Portfolio Epoch Reset), F04 (GUI Multi-Lens Spec)  
**עקרונות יסוד:** Single-Ingestion Multi-Tenant, Zero-Override, Point-in-Time (PiT) Strictness, Single Source of Truth (GCS)

# **1\. תקציר מנהלים ויעדי האפיון**

מסמך זה מגדיר את הרחבה E.2 למנוע הליבה של SIRIX: פרלמנט הסגנונות (Style Parliament). מטרת ההרחבה היא להפוך את המערכת מתיק וירטואלי יחיד למעבדת השוואה כמותית אוטונומית המריצה שלוש פילוסופיות ניהול סיכונים ויציאה שונות במקביל — **Sniper**, **Balanced**, ו-**Trend Rider** — על גבי אותה סריקת שוק יומית.

## **עקרונות ארכיטקטוניים מחייבים**

* **סריקה אחת, ריבוי עדשות (Single-Ingestion, Multi-Tenant Policy):** שלבי איסוף הנתונים (Stage 3: Alpaca IEX / yfinance), סינון היגיינת היקום (הסרת ETFs, קרנות כספיות ו-OTC), חישוב האינדיקטורים הווקטוריים ואימות ה-500-Day Meta-Labeling רצים **פעם אחת בלבד** בכל מחזור EOD. ההפרדה מתבצעת אך ורק בשכבת הקצאת ההון וניהול הפוזיציות (Stage 4).  
* **אפס שכפול Workflows:** כל שלושת התיקים מנוהלים בתוך אותו מחזור ריצה יחיד של `.github/workflows/daily_quant_pipeline.yml` (תזמון `47 21 * * 1-5` UTC), ללא הכפלת קריאות API, זמן ריצה או דקות GitHub Actions.  
* **שמירה מוחלטת על Zero-Override:** המשתמש יכול לבחור באיזו "עדשה" (סגנון) לצפות בממשק ה-GUI, אך אין לו שום יכולת להתערב בעסקאות, לשנות פרמטרים בזמן ריצה או לעקוף את החלטות המנוע.

# **2\. הגדרת 3 סגנונות הפרלמנט (`StylePolicyConfig`)**

כל סגנון מוגדר כאובייקט מדיניות דטרמיניסטי (`StylePolicyConfig`) הקובע את סף הסינון מתוך מאגר הסיגנלים המאושרים (`MetaLabeledSignalSchema`), את תקרת הסיכון, ואת גבולות כלוב ה-Triple-Barrier וה-Chandelier Stop:

| מזהה טכני (tenant\_id) | שם תצוגה | סף כניסה מתוך סיגנלים מאושרים | תקרת Heat | מקס' פוזיציות | תקרת הקצאה | Initial SL | Take Profit | מחסום זמן | Chandelier Ratchet |
| ----- | ----- | ----: | ----: | ----: | ----: | :---- | :---- | ----: | :---- |
| `sniper` | 🎯 Sniper | `Primary Score >= 88 וגם EV >= 0.35R` | 5.0% | 4 | 25% | `1.5 * ATR_14` | `3.5 * ATR_14` | 10 ימי מסחר | `2.0 * ATR_14` מהשיא |
| `balanced` | ⚖️ Balanced (הליבה) | `Primary Score >= 75 וגם EV > 0.0R` | 6.0% | 10 | 15% | `2.0 * ATR_14` | `4.5 * ATR_14` | 14 ימי מסחר | `2.5 * ATR_14` מהשיא |
| `trend_rider` | 🌊 Trend Rider | `Primary Score >= 75 וגם EV > 0.0R` | 6.0% | 8 | 15% | `2.5 * ATR_14` | `None` | 60 ימי מסחר | `3.5 * ATR_14` מהשיא |

## **הרציונל הכמותי של כל סגנון**

1. **Sniper (צלף מרוכז):** מתמקד בקצה העליון של התפלגות המומנטום (`Primary Score >= 88`, `EV >= 0.35R`). סטופ הדוק (`1.5 * ATR`) ויעד מהיר (`3.5 * ATR`) מייצרים תחלופת הון גבוהה ושיעור הצלחה (Win Rate) גבוה בשווקים תנודתיים.  
2. **Balanced (הליבה המאוזנת):** תצורת הבסיס של SIRIX (בהתאם למתודולוגיה של ד"ר מרקוס לופז דה פראדו), המשלבת פיזור של עד 10 פוזיציות תחת תקרת `6.0% Heat` וכלוב Triple-Barrier מאוזן ל-14 ימי מסחר.  
3. **Trend Rider (רוכב מגמות טהור):** בנוי ללכידת התפלגות "זנב שמן" (Fat Tail Capture). ביטול המחסום העליון (`take_profit_atr_mult = None`) והרחבת אופק ההחזקה ל-60 ימי מסחר מאפשרים למניות מובילות לרוץ לאורך מגמות רב-שבועיות, בעוד ש-Chandelier Stop רחב (`3.5 * ATR`) מונע ניעור מוקדם (Whipsaw) בתיקונים טכניים.

# **3\. מודל הנתונים וסכמות Pydantic v2 (`src/schemas.py` & `src/config.py`)**

המערכת תרחיב את `MultiTenantStateStoreSchema` הקיים כך שיאכלס את שלושת התיקים תחת מפתח `tenant_portfolios` בתוך קובץ ה-State המאוחד (`data/state/virtual_portfolio.json` ובמקביל ב-GCS):

```py
from typing import Dict, Literal, Optional
from pydantic import BaseModel, Field

StyleLensId = Literal["sniper", "balanced", "trend_rider"]

class StylePolicyConfig(BaseModel):
    lens_id: StyleLensId
    display_name: str
    min_primary_score: float = Field(..., ge=0.0, le=100.0)
    min_ev_r_multiple: float = Field(..., ge=0.0)
    max_portfolio_heat_pct: float = Field(..., gt=0.0, le=15.0)
    max_open_positions: int = Field(..., ge=1, le=20)
    max_position_notional_pct: float = Field(..., gt=0.0, le=0.50)
    k_stop_atr: float = Field(..., gt=0.0)
    k_profit_atr: Optional[float] = Field(
        default=None, description="None disables upper Take-Profit barrier for pure trend riding"
    )
    max_holding_bars: int = Field(..., ge=1, le=252)
    chandelier_atr_mult: float = Field(..., gt=0.0)
```

## **חוקי שמירת State ואי-תלות בין תיקים**

* **בידוד מוחלט (Tenant Isolation):** החזקת מניה בתיק `sniper` אינה חוסמת את כניסתה לתיק `balanced` או `trend_rider`. בדיקת כפילויות (`Portfolio Exclusion Gate`) מתבצעת בנפרד מול `open_positions` של כל סגנון.  
* **תמיכה ב-`take_profit_price = None`:** במודל `PositionSchema` ובמנוע היציאות (`TripleBarrierPortfolioManager`), כאשר `k_profit_atr` הוא `None` (בסגנון `trend_rider`), `take_profit_price` יישמר כ-`None` והמנוע ידלג על בדיקת המחסום העליון וישתמש אך ורק ב-Chandelier Stop ובמחסום הזמן (60 ימי מסחר).

# **4\. אינטגרציה עם מחזור ה-EOD, איפוס Epoch וטלגרם**

## **4.1 שלב 4 בתזמור היומי (`src/main.py`)**

1. שלבי `STAGE 1` עד `STAGE 3` וכן חישוב `VectorizedFeatureEngine` ו-`PerAssetTripleBarrierBacktester` מתבצעים פעם אחת ומפיקים רשימה ממוינת של סיגנלים מאושרים (`approved_signals`).  
2. עבור כל אחד משלושת הסגנונות (`sniper`, `balanced`, `trend_rider`):  
   * **שלב א' — סגירת פוזיציות ועדכון סטופים:** הרצת `reconcile_open_positions` לפי פרמטרי `StylePolicyConfig` של אותו סגנון (בדיקת SL, TP אם קיים, מחסום זמן `10/14/60`, וקידום חד-כיווני של Chandelier Stop).  
   * **שלב ב' — סינון והקצאת כניסות חדשות:** סינון `approved_signals` לפי `min_primary_score` ו-`min_ev_r_multiple` של הסגנון, הקצאת גודל פוזיציה מבוסס ATR, ואכיפת `max_portfolio_heat_pct`, `max_open_positions` ו-`max_position_notional_pct`.  
3. **כתיבה אטומית וסנכרון GCS:** שמירת כל שלושת התיקים יחד באותה פעולת `os.replace` אטומית והעלאה ל-GCS.

## **4.2 תאימות להרחבה E.1 (Portfolio Epoch Reset)**

בעת הפעלת `RESET_PORTFOLIO_100K` ב-GitHub Actions (`workflow_dispatch`), המערכת מאפסת את שלושת התיקים (`sniper`, `balanced`, `trend_rider`) בו-זמנית ל-\$100,000.00 תחת אותו `epoch_id` וחותמת זמן אחידה, כך שעקומות ההון של שלושת הסגנונות מתחילות מאותה נקודת ייחוס בדיוק.

## **4.3 דיווח מסכם ב-Telegram (src/notifier.py)**

הודעת ה-EOD היומית תציג בראשה טבלת השוואה תמציתית של שלושת הסגנונות (שווי תיק, תשואה מצטברת, Heat פעיל, ומספר פוזיציות), ולאחריה פירוט תנועות מלא עבור תיק הליבה (`balanced`) וסיכום כניסות/יציאות ב-`sniper` וב-`trend_rider`.

# **5\. שערי אימות ובדיקות חובה (`pytest` & `ruff`)**

לפני מיזוג הקוד לענף `main`, יש להוסיף ולעבור את הבדיקות הבאות ב-`tests/test_quant_engine.py`:

* `test_style_parliament_single_ingestion_multi_tenant_isolation`: אימות שסגירה או כניסה ב-`sniper` אינה משפיעה על `balanced` או `trend_rider`.  
* `test_trend_rider_uncapped_take_profit_and_60d_horizon`: אימות ש-`trend_rider` אינו סוגר פוזיציה בעליות חדות (`+10 * ATR`) וממתין אך ורק ל-Chandelier Stop (`3.5 * ATR`) או למחסום זמן של 60 ימי מסחר.  
* `test_sniper_strict_entry_gate_and_tight_barriers`: אימות שסיגנל עם `Primary Score = 80` מתקבל ב-`balanced` אך נדחה ב-`sniper` (`< 88`).  
* `test_parliament_epoch_reset_synchronizes_all_lenses`: אימות שאיפוס תיק מאפס את כל שלושת הסגנונות ל-\$100,000.00 בו-זמנית.

