import sqlite3
import re
import logging
import sys
import os
import shutil
import io
import csv
from datetime import datetime, timedelta
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
    ConversationHandler,
)
from collections import Counter

# تكوين التسجيل
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# ضمان ترميز الإخراج إلى UTF-8 لتفادي UnicodeEncodeError عند الطباعة على بعض البيئات
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

# حالات المحادثة
WAITING_FOR_REPORT, WAITING_FOR_MORE_REPORT, WAITING_FOR_PREVIOUS_BALANCE, WAITING_FOR_CURRENT_BALANCE = range(4)

# Token البوت - استبدله بالتوكن الخاص بك
BOT_TOKEN = "8378956496:AAGLtj8pzyb5a6w9OuCXXcFWL3qvLlYUwCw"

class DatabaseManager:
    def __init__(self):
        self.conn = sqlite3.connect('flexy_bot.db', check_same_thread=False)
        self.create_tables()
        self.update_tables()  # تحديث الجداول إذا لزم الأمر

    def create_tables(self):
        cursor = self.conn.cursor()

        # جدول العمليات اليومية
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                amount REAL NOT NULL,
                interest REAL NOT NULL,
                phone_number TEXT,
                transaction_time TEXT,
                transaction_type TEXT DEFAULT 'FLEXY',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # جدول الأرصدة اليومية
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS daily_balances (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT UNIQUE NOT NULL,
                previous_balance REAL DEFAULT 0,
                current_balance REAL DEFAULT 0,
                total_transactions REAL DEFAULT 0,
                total_interest REAL DEFAULT 0,
                calculated_balance REAL DEFAULT 0,
                difference REAL DEFAULT 0,
                verified BOOLEAN DEFAULT FALSE,
                notes TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # جدول إعدادات المستخدم
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER PRIMARY KEY,
                chat_id TEXT NOT NULL,
                language TEXT DEFAULT 'ar',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        self.conn.commit()

    def update_tables(self):
        """تحديث الجداول بإضافة الأعمدة الجديدة إذا لزم الأمر"""
        cursor = self.conn.cursor()

        # التحقق من وجود عمود transaction_type في جدول transactions
        cursor.execute("PRAGMA table_info(transactions)")
        columns = [column[1] for column in cursor.fetchall()]

        if 'transaction_type' not in columns:
            try:
                cursor.execute('ALTER TABLE transactions ADD COLUMN transaction_type TEXT DEFAULT "FLEXY"')
                self.conn.commit()
                logger.info("تمت إضافة عمود transaction_type إلى جدول transactions")
            except sqlite3.OperationalError as e:
                logger.error(f"خطأ في إضافة العمود: {e}")

    def save_transaction(self, amount, interest, phone_number=None, transaction_time=None, transaction_type='FLEXY'):
        today = datetime.now().strftime("%Y-%m-%d")
        cursor = self.conn.cursor()

        try:
            cursor.execute('''
                INSERT INTO transactions (date, amount, interest, phone_number, transaction_time, transaction_type)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (today, amount, interest, phone_number, transaction_time, transaction_type))
            self.conn.commit()
        except sqlite3.OperationalError as e:
            # إذا كان العمود غير موجود، نحاول بدون transaction_type
            if "no such column: transaction_type" in str(e):
                cursor.execute('''
                    INSERT INTO transactions (date, amount, interest, phone_number, transaction_time)
                    VALUES (?, ?, ?, ?, ?)
                ''', (today, amount, interest, phone_number, transaction_time))
                self.conn.commit()
            else:
                raise e

    def save_daily_balance(self, date, previous_balance, current_balance, total_transactions,
                          total_interest, calculated_balance, difference, verified, notes):
        cursor = self.conn.cursor()

        cursor.execute('''
            INSERT OR REPLACE INTO daily_balances
            (date, previous_balance, current_balance, total_transactions, total_interest,
             calculated_balance, difference, verified, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (date, previous_balance, current_balance, total_transactions, total_interest,
              calculated_balance, difference, verified, notes))
        self.conn.commit()
        return True

    def get_previous_day_balance(self):
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        cursor = self.conn.cursor()
        cursor.execute('SELECT current_balance FROM daily_balances WHERE date = ?', (yesterday,))
        result = cursor.fetchone()
        return result[0] if result else None

    def get_daily_stats(self, date=None):
        if not date:
            date = datetime.now().strftime("%Y-%m-%d")

        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT * FROM daily_balances WHERE date = ?
        ''', (date,))

        result = cursor.fetchone()
        return result

    def get_transactions_by_date(self, date=None):
        if not date:
            date = datetime.now().strftime("%Y-%m-%d")

        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT * FROM transactions WHERE date = ? ORDER BY transaction_time
        ''', (date,))

        return cursor.fetchall()

    def get_weekly_stats(self):
        week_start = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT
                SUM(total_transactions),
                SUM(total_interest),
                AVG(difference)
            FROM daily_balances
            WHERE date >= ?
        ''', (week_start,))

        result = cursor.fetchone()
        return result if result else (0, 0, 0)

    def get_monthly_stats(self):
        month_start = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")

        cursor = self.conn.cursor()
        cursor.execute('''
            SELECT
                SUM(total_transactions),
                SUM(total_interest),
                AVG(difference)
            FROM daily_balances
            WHERE date >= ?
        ''', (month_start,))

        result = cursor.fetchone()
        return result if result else (0, 0, 0)

class DataExtractor:
    def __init__(self):
        self.patterns = [
            r'FLEXY => -(\d+(?:\.\d{1,2})?) Da',  # يدعم وجود/عدم وجود .00
            r'CRT ADSL \d+ => -(\d+(?:\.\d{1,2})?) Da',  # يدعم وجود/عدم وجود .00
        ]

    def extract_amounts(self, text):
        amounts = []

        for pattern in self.patterns:
            matches = re.findall(pattern, text)
            for match in matches:
                try:
                    amount = float(match)
                    if 10 <= amount <= 100000:
                        amounts.append(amount)
                except ValueError:
                    continue

        return amounts

    def extract_transaction_details(self, text):
        lines = text.split('\n')
        transactions = []

        for line in lines:
            # البحث عن النمط القديم (FLEXY)
            phone_match = re.search(r'(\d{10})', line)
            time_match = re.search(r'T:(\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2})', line)
            amount_match_flexy = re.search(r'FLEXY => -(\d+(?:\.\d{1,2})?) Da', line)

            # التعامل مع نمط FLEXY
            if amount_match_flexy:
                transaction = {
                    'amount': float(amount_match_flexy.group(1)),
                    'phone_number': phone_match.group(1) if phone_match else None,
                    'time': time_match.group(1) if time_match else None,
                    'type': 'FLEXY'
                }
                transactions.append(transaction)

            # التعامل مع نمط CRT ADSL الجديد مع الرمز 👉
            crt_match = re.search(r'(\d+)👉\s*(\d{10})\s*:\s*CRT ADSL\s*(\d+(?:\.\d{1,2})?)\s*=>\s*-(\d+(?:\.\d{1,2})?)\s*Da\s*T:(\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2})', line)
            if crt_match:
                transaction = {
                    'amount': float(crt_match.group(4)),
                    'phone_number': crt_match.group(2),
                    'time': crt_match.group(5),
                    'type': 'CRT ADSL'
                }
                transactions.append(transaction)
                continue

            # محاولة أخرى للتعرف على CRT ADSL بدون الرمز 👉
            crt_simple_match = re.search(r'CRT ADSL\s*(\d+(?:\.\d{1,2})?)\s*=>\s*-(\d+(?:\.\d{1,2})?)\s*Da', line)
            if crt_simple_match:
                transaction = {
                    'amount': float(crt_simple_match.group(2)),
                    'phone_number': phone_match.group(1) if phone_match else None,
                    'time': time_match.group(1) if time_match else None,
                    'type': 'CRT ADSL'
                }
                transactions.append(transaction)

        return transactions


def _chunk_text(text: str, limit: int = 4000):
    """تجزئة النص إلى أجزاء لا تتجاوز حد تيليجرام (~4096). نستخدم هامش أمان."""
    chunks = []
    current = []
    current_len = 0
    for line in text.split('\n'):
        # أضف +1 لحساب \n الذي سنعيد إضافته لاحقاً
        add_len = len(line) + 1
        if current_len + add_len > limit and current:
            chunks.append('\n'.join(current))
            current = [line]
            current_len = add_len
        else:
            current.append(line)
            current_len += add_len
    if current:
        chunks.append('\n'.join(current))
    return chunks


def backup_database() -> str:
    """إنشاء نسخة احتياطية من قاعدة البيانات في مجلد backups وإرجاع مسار النسخة."""
    try:
        os.makedirs('backups', exist_ok=True)
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        # استنتاج اسم الملف الحالي (أول ملف .db في الجذر)
        db_files = [f for f in os.listdir('.') if f.endswith('.db') and os.path.isfile(f)]
        if not db_files:
            return ''
        src = max(db_files, key=lambda f: os.path.getmtime(f))
        dst = os.path.join('backups', f"{os.path.splitext(src)[0]}_{timestamp}.db")
        shutil.copy2(src, dst)
        return dst
    except Exception:
        return ''


def build_daily_csv(transactions: list, date_str: str) -> bytes:
    """تحويل عمليات اليوم إلى CSV بترميز UTF-8 وإرجاعها كـ bytes."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['#', 'date', 'time', 'type', 'phone', 'amount', 'interest'])
    for idx, (amount, interest, phone, time, transaction_type) in enumerate(transactions, start=1):
        writer.writerow([idx, date_str, time or '', transaction_type, phone or '', f"{amount:.2f}", f"{interest:.2f}"])
    return output.getvalue().encode('utf-8')

# تهيئة الكلاسات
db_manager = DatabaseManager()
data_extractor = DataExtractor()

# وظائف البوت الرئيسية
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """بدء المحادثة وعرض الأوامر المتاحة"""
    user = update.effective_user
    
    # رسالة ترحيب منظمة ومقسمة
    welcome_text = f"""🎯 **مرحباً {user.first_name}!**

أنا بوتك المحاسبي الذكي لإدارة عمليات FLEXY وCRT ADSL

📋 **كيفية الاستخدام:**
1️⃣ أرسل تقرير HBtelecom (يمكن تقسيمه على عدة رسائل)
2️⃣ أرسل "تم" عند الانتهاء
3️⃣ أدخل رصيد الأمس واليوم
4️⃣ احصل على تقرير مفصل مع التحقق

💡 **نصائح:**
• يمكنك إرسال التقرير على عدة رسائل
• البوت يتعرف على عمليات FLEXY وCRT ADSL تلقائياً
• يحسب الفائدة حسب الشرائح (10/20/50 دينار)"""

    # أزرار التنقل الرئيسية
    keyboard = [
        [InlineKeyboardButton("📊 تقرير جديد", callback_data="new_report")],
        [InlineKeyboardButton("📈 السجل التاريخي", callback_data="history"),
         InlineKeyboardButton("📅 التقرير الأسبوعي", callback_data="week")],
        [InlineKeyboardButton("📆 التقرير الشهري", callback_data="month"),
         InlineKeyboardButton("❓ المساعدة", callback_data="help")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(welcome_text, reply_markup=reply_markup)
    return WAITING_FOR_REPORT

# ===== إعدادات قابلة للتخصيص ===== #
DEFAULT_SETTINGS = {
    'interest_low': 10.0,
    'interest_mid': 20.0,
    'interest_high': 50.0,
    'diff_tolerance': 10.0,
    'language': 'ar'
}

def get_settings(context: ContextTypes.DEFAULT_TYPE) -> dict:
    if 'settings' not in context.bot_data:
        context.bot_data['settings'] = DEFAULT_SETTINGS.copy()
    return context.bot_data['settings']

async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    s = get_settings(context)
    text = (
        "⚙️ **الإعدادات الحالية**\n"
        f"• فائدة أقل من 500: {s['interest_low']:.0f}\n"
        f"• فائدة 500-999: {s['interest_mid']:.0f}\n"
        f"• فائدة 1000+: {s['interest_high']:.0f}\n"
        f"• حد الفرق المقبول: {s['diff_tolerance']:.0f}\n"
        f"• اللغة: {s['language']}\n\n"
        "يمكنك التعديل عبر الأزرار أو الأمر: /set_interest 10 20 50\n"
        "أو /set_diff 10 ، /set_lang ar|fr"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("تعديل الفائدة", callback_data="settings:interest"),
         InlineKeyboardButton("تعديل حد الفرق", callback_data="settings:diff")],
        [InlineKeyboardButton("اللغة", callback_data="settings:lang")],
        [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")]
    ])
    await update.message.reply_text(text, reply_markup=kb)

async def set_interest_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        low, mid, high = map(float, context.args[:3])
    except Exception:
        await update.message.reply_text("❌ استخدم: /set_interest 10 20 50")
        return
    s = get_settings(context)
    s['interest_low'] = low
    s['interest_mid'] = mid
    s['interest_high'] = high
    await update.message.reply_text("✅ تم تحديث شرائح الفائدة.")

async def set_diff_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        tol = float(context.args[0])
    except Exception:
        await update.message.reply_text("❌ استخدم: /set_diff 10")
        return
    s = get_settings(context)
    s['diff_tolerance'] = tol
    await update.message.reply_text("✅ تم تحديث حد الفرق.")

async def set_lang_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        lang = context.args[0].lower()
        if lang not in ['ar', 'fr']:
            raise ValueError
    except Exception:
        await update.message.reply_text("❌ استخدم: /set_lang ar أو /set_lang fr")
        return
    s = get_settings(context)
    s['language'] = lang
    await update.message.reply_text("✅ تم تغيير اللغة.")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """عرض رسالة المساعدة"""
    help_text = """
    📖 **مساعدة بوت FLEXY وCRT ADSL المحاسبي**

🔹 **كيفية العمل:**
1. أرسل تقرير HBtelecom كما تفعل عادة (يمكن إرساله على عدة رسائل)
2. عند الانتهاء، أرسل "تم" أو /done
3. سيطلب منك البوت إدخال رصيد الأمس (الباقي من اليوم السابق)
4. ثم إدخال رصيد اليوم (المبلغ الموجود حالياً في الصندوق)
5. سيقوم البوت تلقائياً بالتحقق من المطابقة وإصدار التقرير

🔹 **قواعد حساب الفائدة:**
• أقل من 500 → 10 دينار
• من 500 إلى أقل من 1000 → 20 دينار
• 1000 فأكثر → 50 دينار

🔹 **معادلة التحقق:**
رصيد اليوم = رصيد الأمس + إجمالي المبيعات + الفائدة

💬 للاستفسارات، تواصل مع المطور.
    """
    # أزرار للعودة للقائمة الرئيسية
    keyboard = [[InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(help_text, reply_markup=reply_markup)

async def handle_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """معالجة الجزء الأول من التقرير المرسل من المستخدم"""
    user_text = update.message.text
    user_id = update.message.from_user.id

    # تهيئة تخزين التقرير إذا كان هذا هو الجزء الأول
    if 'full_report' not in context.user_data:
        context.user_data['full_report'] = user_text
    else:
        context.user_data['full_report'] += "\n" + user_text

    # إعلام المستخدم بأننا ننتظر المزيد
    await update.message.reply_text(
        "✅ تم استلام جزء من التقرير. يمكنك إرسال المزيد من الأجزاء أو إرسال 'تم' عند الانتهاء.",
        reply_markup=ReplyKeyboardMarkup([['تم']], one_time_keyboard=True, resize_keyboard=True)
    )

    return WAITING_FOR_MORE_REPORT

async def handle_more_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """معالجة الأجزاء الإضافية من التقرير"""
    user_text = update.message.text
    user_id = update.message.from_user.id

    # إذا كان المستخدم يريد إنهاء التقرير
    if user_text.lower() in ['تم', 'done', '/done']:
        full_report = context.user_data.get('full_report', '')

        if not full_report:
            await update.message.reply_text(
                "❌ لم يتم إرسال أي تقرير. الرجاء إرسال تقرير HBtelecom أولاً."
            )
            return WAITING_FOR_REPORT

        # استخراج المبالغ من التقرير الكامل
        transactions_details = data_extractor.extract_transaction_details(full_report)

        if not transactions_details:
            await update.message.reply_text(
                "❌ لم أتمكن من العثور على أي مبالغ في التقرير. "
                "يرجى التأكد من إرسال تقرير صحيح من HBtelecom."
            )
            return WAITING_FOR_REPORT

        # حساب الفائدة والعمليات
        total_interest = 0
        transactions = []

        for detail in transactions_details:
            amount = detail['amount']
            phone = detail['phone_number']
            time = detail['time']
            transaction_type = detail['type']

            settings = get_settings(context)
            if amount < 500:
                interest = settings['interest_low']
            elif 500 <= amount < 1000:
                interest = settings['interest_mid']
            else:
                interest = settings['interest_high']

            total_interest += interest
            transactions.append((amount, interest, phone, time, transaction_type))

        # حفظ البيانات مؤقتاً
        context.user_data['transactions'] = transactions
        context.user_data['total_amount'] = sum(amount for amount, interest, phone, time, transaction_type in transactions)
        context.user_data['total_interest'] = total_interest
        context.user_data['full_report_text'] = full_report

        # طلب إدخال رصيد الأمس (Inline تأكيد)
        previous_balance = db_manager.get_previous_day_balance()
        if previous_balance is not None:
            keyboard = [
                [InlineKeyboardButton("نعم", callback_data=f"prev_yes:{previous_balance}"),
                 InlineKeyboardButton("لا", callback_data="prev_no")] 
            ]
            await update.message.reply_text(
                f"💵 الرصيد المعروف من الأمس: {previous_balance} دينار\nهل تريد استخدام هذا الرصيد؟",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return WAITING_FOR_PREVIOUS_BALANCE
        else:
            await update.message.reply_text(
                "💰 الرجاء إدخال المبلغ المتبقي في الصندوق من يوم أمس:",
                reply_markup=ReplyKeyboardRemove()
            )
        return WAITING_FOR_PREVIOUS_BALANCE
    else:
        # إضافة النص إلى التقرير الكامل
        context.user_data['full_report'] += "\n" + user_text
        await update.message.reply_text(
            "✅ تمت إضافة الجزء إلى التقرير. يمكنك إرسال المزيد أو إرسال 'تم' عند الانتهاء."
        )
        return WAITING_FOR_MORE_REPORT

async def handle_previous_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """معالجة رصيد الأمس"""
    user_text = update.message.text
    user_id = update.message.from_user.id

    if user_text.lower() in ['نعم', 'yes']:
        previous_balance = db_manager.get_previous_day_balance()
        if previous_balance is None:
            await update.message.reply_text(
                "❌ لا يوجد رصيد مسجل للأمس. الرجاء إدخال الرصيد يدوياً:"
            )
            return WAITING_FOR_PREVIOUS_BALANCE
    else:
        try:
            previous_balance = float(user_text)
        except ValueError:
            await update.message.reply_text(
                "❌ الرجاء إدخال رقم صحيح للمبلغ:"
            )
            return WAITING_FOR_PREVIOUS_BALANCE

    context.user_data['previous_balance'] = previous_balance

    await update.message.reply_text(
        "💰 الرجاء إدخال المبلغ الموجود في الصندوق الآن:",
        reply_markup=ReplyKeyboardRemove()
    )

    return WAITING_FOR_CURRENT_BALANCE

async def handle_current_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """معالجة رصيد اليوم وإصدار التقرير"""
    user_text = update.message.text
    user_id = update.message.from_user.id

    try:
        current_balance = float(user_text)
    except ValueError:
        await update.message.reply_text(
            "❌ الرجاء إدخال رقم صحيح للمبلغ:"
        )
        return WAITING_FOR_CURRENT_BALANCE

    # استرجاع البيانات المؤقتة
    transactions = context.user_data.get('transactions', [])
    total_amount = context.user_data.get('total_amount', 0)
    total_interest = context.user_data.get('total_interest', 0)
    previous_balance = context.user_data.get('previous_balance', 0)
    full_report_text = context.user_data.get('full_report_text', '')

    # حساب الرصيد المتوقع والتحقق (المبيعات تُضاف للرصيد)
    calculated_balance = previous_balance + total_amount + total_interest
    difference = current_balance - calculated_balance
    settings = get_settings(context)
    verified = abs(difference) <= settings['diff_tolerance']

    # حفظ البيانات في قاعدة البيانات
    today = datetime.now().strftime("%Y-%m-%d")

    # حفظ العمليات
    for amount, interest, phone, time, transaction_type in transactions:
        db_manager.save_transaction(amount, interest, phone, time, transaction_type)

    # حفظ الأرصدة
    notes = "تحقق تلقائي" if verified else f"فرق: {difference:.2f} دينار"
    db_manager.save_daily_balance(
        date=today,
        previous_balance=previous_balance,
        current_balance=current_balance,
        total_transactions=total_amount,
        total_interest=total_interest,
        calculated_balance=calculated_balance,
        difference=difference,
        verified=verified,
        notes=notes
    )

    # إرسال التقرير النهائي
    await send_final_report(update, transactions, total_amount, total_interest,
                           previous_balance, current_balance, calculated_balance,
                           difference, verified, full_report_text)

    # مسح البيانات المؤقتة
    context.user_data.clear()

    return ConversationHandler.END

async def send_final_report(update, transactions, total_amount, total_interest,
                           previous_balance, current_balance, calculated_balance,
                           difference, verified, full_report_text):
    """إرسال التقرير النهائي بنفس تنسيق الصورة"""
    # التقرير الأول (مشابه للصورة)
    report_lines = []

    # تاريخ اليوم
    today_arabic = datetime.now().strftime("%d/%m/%Y")
    report_lines.append(f"**{today_arabic}**")

    # حساب الرصيد المتبقي بعد كل عملية
    running_balance = previous_balance

    for i, (amount, interest, phone, time, transaction_type) in enumerate(transactions, start=1):
        # إضافة العملية
        if transaction_type == 'FLEXY':
            report_lines.append(f"{i} 💬 {phone} : FLEXY => -{amount:.2f} Da T:{time}")
        else:  # CRT ADSL
            report_lines.append(f"{i} 👉 {phone} : CRT ADSL {amount:.0f} => -{amount:.2f} Da T:{time}")

        # تحديث الرصيد المتبقي
        running_balance -= amount
        report_lines.append(f"- **Rest:** 💬 {running_balance:.0f} Da")

    # إضافة إجمالي عدد العمليات والرصيد النهائي
    report_lines.append(f"Nombre operation: {len(transactions)}")
    report_lines.append(f"- **Rest compt:** {running_balance:.0f} Da – 💬")

    # إرسال ملخص قصير قبل التفاصيل
    summary = [
        "🔔 **ملخص سريع لليوم**",
        f"• عدد العمليات: {len(transactions)}",
        f"• إجمالي المبيعات: {total_amount:.2f} دينار",
        f"• الفائدة: {total_interest:.2f} دينار",
        f"• المتوقع: {calculated_balance:.2f} مقابل الفعلي: {current_balance:.2f}",
        ("• النتيجة: ✅ مضبوط" if verified else f"• النتيجة: ⚠️ فرق {difference:.2f}")
    ]
    detail_button = InlineKeyboardMarkup([[InlineKeyboardButton("عرض التفاصيل", callback_data="show_details")]])
    await update.message.reply_text("\n".join(summary), reply_markup=detail_button)

    # إرسال التقرير الأول (قد يكون طويلاً، لذا نقسمه)
    first_report = "\n".join(report_lines)
    for part in _chunk_text(first_report, limit=4000):
        await update.message.reply_text(part)

    # التقرير الثاني (التحليل والنتائج)
    report_lines2 = []
    report_lines2.append("✅ **تم تحليل التقرير والتحقق من الصندوق**")
    report_lines2.append("━" * 40)

    # قسم الأرصدة
    report_lines2.append("💰 **الأرصدة:**")
    report_lines2.append(f"• رصيد الأمس: {previous_balance:.2f} دينار")
    report_lines2.append(f"• إجمالي مبيعات اليوم: {total_amount:.2f} دينار")
    report_lines2.append(f"• الفائدة اليومية: {total_interest:.2f} دينار")
    report_lines2.append(f"• الرصيد المتوقع: {calculated_balance:.2f} دينار")
    report_lines2.append(f"• الرصيد الفعلي: {current_balance:.2f} دينار")

    # قسم التحقق
    report_lines2.append("")
    report_lines2.append("📊 **نتيجة التحقق:**")
    if verified:
        report_lines2.append("✅ الصندوق مضبوط تماماً")
    else:
        report_lines2.append(f"⚠️ هناك فرق: {difference:.2f} دينار")
        if difference > 0:
            report_lines2.append("💡 هناك زيادة في الصندوق")
        else:
            report_lines2.append("💡 هناك نقص في الصندوق")

    # قسم العمليات
    report_lines2.append("")
    report_lines2.append("📈 **إحصائيات العمليات:**")
    report_lines2.append(f"• عدد العمليات: {len(transactions)}")

    # حساب تكرر المبالغ
    amount_counter = Counter(amount for amount, interest, phone, time, transaction_type in transactions)
    for amount, count in amount_counter.most_common(5):
        if amount < 500:
            interest_per = 10
        elif 500 <= amount < 1000:
            interest_per = 20
        else:
            interest_per = 50

        total_interest_for_amount = count * interest_per
        report_lines2.append(f"• {amount:.0f} دينار: {count} مرة ← فائدة: {total_interest_for_amount} دينار")

    # إرسال التقرير الثاني (تقسيم عند الحاجة)
    second_report = "\n".join(report_lines2)
    for part in _chunk_text(second_report, limit=4000):
        await update.message.reply_text(part)

    # رسالة تهنئة
    if total_interest >= 100:
        await update.message.reply_text(f"🎉 ممتاز! فائدتك اليومية {total_interest:.2f} دينار! حافظ على هذا الأداء!")
    elif total_interest > 0:
        await update.message.reply_text(f"👍 جيد! فائدتك اليومية {total_interest:.2f} دينار.")

    # إنشاء نسخة احتياطية وإعلام المستخدم
    backup_path = backup_database()
    if backup_path:
        await update.message.reply_text("💾 تم إنشاء نسخة احتياطية تلقائياً لقاعدة البيانات.")

    # إرسال CSV للعمليات
    today_str = datetime.now().strftime("%Y-%m-%d")
    csv_bytes = build_daily_csv(transactions, today_str)
    try:
        await update.message.reply_document(document=csv_bytes, filename=f"transactions_{today_str}.csv",
                                           caption="📎 CSV لعمليات اليوم")
    except Exception:
        pass

async def done_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """معالجة أمر إنهاء إرسال التقرير"""
    return await handle_more_report(update, context)

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """إلغاء المحادثة"""
    await update.message.reply_text(
        "تم إلغاء العملية. يمكنك البدء مرة أخرى بإرسال /start",
        reply_markup=ReplyKeyboardRemove()
    )
    context.user_data.clear()
    return ConversationHandler.END

async def show_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """عرض السجل التاريخي"""
    stats = db_manager.get_daily_stats()

    if not stats:
        await update.message.reply_text("❌ لا توجد بيانات تاريخية.")
        return

    _, date, prev_balance, curr_balance, total_trans, total_int, calc_balance, diff, verified, notes, _created_at = stats

    report_text = f"""
📅 **التقرير التاريخي - {date}**

💰 **الأرصدة:**
• رصيد الأمس: {prev_balance:.2f} دينار
• إجمالي المبيعات: {total_trans:.2f} دينار
• الفائدة اليومية: {total_int:.2f} دينار
• الرصيد المتوقع: {calc_balance:.2f} دينار
• الرصيد الفعلي: {curr_balance:.2f} دينار

📊 **التحقق:**
• الفرق: {diff:.2f} دينار
• الحالة: {'✅ مضبوط' if verified else '⚠️ يوجد فرق'}
• الملاحظات: {notes}
    """

    # أزرار للعودة للقائمة الرئيسية
    keyboard = [[InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(report_text, reply_markup=reply_markup)

async def weekly_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """عرض التقرير الأسبوعي"""
    weekly_stats = db_manager.get_weekly_stats()
    total_trans, total_int, avg_diff = weekly_stats

    report_text = f"""
📈 **تقرير أسبوعي - آخر 7 أيام**

• إجمالي المبيعات: {total_trans:.2f} دينار
• الفائدة الإجمالية: {total_int:.2f} دينار
• متوسط الفرق اليومي: {avg_diff:.2f} دينار

📊 **ملخص الأداء:**
"""

    if total_int > 500:
        report_text += "أداء ممتاز! حافظ على هذا المستوى 🎉"
    elif total_int > 200:
        report_text += "أداء جيد! يمكنك التحسين أكثر 💪"
    else:
        report_text += "هناك مجال للتحسين، حاول زيادة عدد العمليات 📈"

    # أزرار للعودة للقائمة الرئيسية
    keyboard = [[InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(report_text, reply_markup=reply_markup)

async def monthly_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """عرض التقرير الشهري"""
    monthly_stats = db_manager.get_monthly_stats()
    total_trans, total_int, avg_diff = monthly_stats

    report_text = f"""
📅 **تقرير شهري - آخر 30 يوماً**

• إجمالي المبيعات: {total_trans:.2f} دينار
• الفائدة الإجمالية: {total_int:.2f} دينار
• متوسط الفرق اليومي: {avg_diff:.2f} دينار

🏆 **إنجاز الشهر:**
"""

    if total_int > 2000:
        report_text += "أداء استثنائي! أنت على الطريق الصحيح 🚀"
    elif total_int > 1000:
        report_text += "أداء ممتاز! استمر في العمل الجاد 💯"
    else:
        report_text += "أداء جيد، يمكنك تحقيق المزيد بالاستمرارية 📊"

    # أزرار للعودة للقائمة الرئيسية
    keyboard = [[InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(report_text, reply_markup=reply_markup)

# ===== ميزات التاريخ، الفلاتر، والصفحات ===== #
def build_last_7_days_keyboard(prefix: str = "date") -> InlineKeyboardMarkup:
    today = datetime.now().date()
    rows = []
    row = []
    for i in range(7):
        d = today - timedelta(days=i)
        date_str = d.strftime('%Y-%m-%d')
        label = d.strftime('%d/%m')
        row.append(InlineKeyboardButton(label, callback_data=f"{prefix}:{date_str}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")])
    return InlineKeyboardMarkup(rows)

async def list_dates(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("🗓️ اختر تاريخاً من آخر 7 أيام:", reply_markup=build_last_7_days_keyboard())

def filter_transactions(transactions: list, filter_type: str | None) -> list:
    if not filter_type or filter_type == 'all':
        return transactions
    if filter_type.upper() == 'FLEXY':
        return [t for t in transactions if t[4] == 'FLEXY']
    if filter_type.upper() == 'CRT':
        return [t for t in transactions if t[4] == 'CRT ADSL']
    return transactions

def paginate(items: list, page: int, per_page: int) -> tuple[list, int]:
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    start = (page - 1) * per_page
    end = start + per_page
    return items[start:end], total_pages

async def show_date_report(update_or_query, context: ContextTypes.DEFAULT_TYPE, date_str: str, filter_type: str = 'all', page: int = 1, per_page: int = 20):
    # الحصول على ملخص اليوم من daily_balances
    stats = db_manager.get_daily_stats(date=date_str)
    if not stats:
        text = f"❌ لا توجد بيانات ليوم {date_str}."
        if hasattr(update_or_query, 'message') and update_or_query.message:
            await update_or_query.message.reply_text(text, reply_markup=build_last_7_days_keyboard())
        else:
            await update_or_query.edit_message_text(text, reply_markup=build_last_7_days_keyboard())
        return

    _, date, prev_balance, curr_balance, total_trans, total_int, calc_balance, diff, verified, notes, _created_at = stats

    # جلب العمليات وتطبيق الفلتر والصفحات
    tx = db_manager.get_transactions_by_date(date=date_str)
    # تحويل إلى نفس الشكل المستخدم داخلياً (amount, interest, phone, time, type)
    tx_tuples = [(t[2], t[3], t[4], t[5], t[6] if len(t) > 6 else 'FLEXY') for t in tx]
    tx_filtered = filter_transactions(tx_tuples, filter_type)
    page_items, total_pages = paginate(tx_filtered, page, per_page)

    # ملخص علوي
    lines = [
        f"📅 **{date}**",
        f"• إجمالي المبيعات: {total_trans:.2f} دينار",
        f"• الفائدة: {total_int:.2f} دينار",
        f"• المتوقع: {calc_balance:.2f} مقابل الفعلي: {curr_balance:.2f}",
        ("• النتيجة: ✅ مضبوط" if verified else f"• النتيجة: ⚠️ فرق {diff:.2f}"),
        "",
        f"📄 **تفاصيل ({filter_type.upper() if filter_type!='all' else 'ALL'}) صفحة {page}/{total_pages}:"
    ]
    running_balance = prev_balance
    for idx, (amount, interest, phone, time, ttype) in enumerate(page_items, start=1 + (page-1)*per_page):
        if ttype == 'FLEXY':
            lines.append(f"{idx} 💬 {phone} : FLEXY => -{amount:.2f} Da T:{time}")
        else:
            lines.append(f"{idx} 👉 {phone} : CRT ADSL {amount:.0f} => -{amount:.2f} Da T:{time}")
        running_balance -= amount
        lines.append(f"- **Rest:** 💬 {running_balance:.0f} Da")

    # أزرار الفلترة والصفحات
    nav_row = []
    if page > 1:
        nav_row.append(InlineKeyboardButton("⬅️ السابق", callback_data=f"txpage:{date_str}:{filter_type}:{page-1}"))
    if page < total_pages:
        nav_row.append(InlineKeyboardButton("التالي ➡️", callback_data=f"txpage:{date_str}:{filter_type}:{page+1}"))

    filter_row = [
        InlineKeyboardButton("الكل", callback_data=f"txfilter:{date_str}:all:1"),
        InlineKeyboardButton("FLEXY", callback_data=f"txfilter:{date_str}:FLEXY:1"),
        InlineKeyboardButton("CRT", callback_data=f"txfilter:{date_str}:CRT:1"),
    ]
    rows = [filter_row]
    if nav_row:
        rows.append(nav_row)
    rows.append([InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")])
    markup = InlineKeyboardMarkup(rows)

    text = "\n".join(lines)
    if hasattr(update_or_query, 'message') and update_or_query.message:
        await update_or_query.message.reply_text(text, reply_markup=markup)
    else:
        await update_or_query.edit_message_text(text, reply_markup=markup)

async def today_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    date_str = datetime.now().strftime('%Y-%m-%d')
    await show_date_report(update, context, date_str)

async def export_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    date_str = datetime.now().strftime('%Y-%m-%d')
    tx = db_manager.get_transactions_by_date(date=date_str)
    tx_tuples = [(t[2], t[3], t[4], t[5], t[6] if len(t) > 6 else 'FLEXY') for t in tx]
    csv_bytes = build_daily_csv(tx_tuples, date_str)
    try:
        await update.message.reply_document(document=csv_bytes, filename=f"transactions_{date_str}.csv",
                                           caption=f"📎 CSV — {date_str}")
    except Exception:
        await update.message.reply_text("❌ تعذر إرسال ملف CSV.")

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """معالج الأزرار التفاعلية"""
    query = update.callback_query
    await query.answer()
    
    if query.data == "new_report":
        await query.edit_message_text("📊 **تقرير جديد**\n\nأرسل تقرير HBtelecom الآن:")
        return WAITING_FOR_REPORT
    elif query.data.startswith("prev_yes:"):
        try:
            previous_balance = float(query.data.split(":", 1)[1])
            context.user_data['previous_balance'] = previous_balance
        except Exception:
            context.user_data['previous_balance'] = 0.0
        await query.edit_message_text("💰 الرجاء إدخال المبلغ الموجود في الصندوق الآن:")
        return WAITING_FOR_CURRENT_BALANCE
    elif query.data == "prev_no":
        await query.edit_message_text("💰 الرجاء إدخال المبلغ المتبقي في الصندوق من يوم أمس:")
        return WAITING_FOR_PREVIOUS_BALANCE
    elif query.data == "history":
        await show_history(update, context)
    elif query.data == "week":
        await weekly_report(update, context)
    elif query.data == "month":
        await monthly_report(update, context)
    elif query.data == "help":
        await help_command(update, context)
    elif query.data == "main_menu":
        await start(update, context)
    elif query.data == "show_details":
        # لا شيء هنا؛ التفاصيل تُرسل بالفعل بعد الملخص
        await query.answer("سيتم عرض التفاصيل في الرسائل التالية.")
    elif query.data.startswith("date:"):
        date_str = query.data.split(":", 1)[1]
        await show_date_report(update, context, date_str)
    elif query.data.startswith("txfilter:"):
        _, date_str, filter_type, page = query.data.split(":")
        await show_date_report(update, context, date_str, filter_type=filter_type, page=int(page))
    elif query.data == "settings:interest":
        await query.edit_message_text("أرسل الأمر: /set_interest 10 20 50")
    elif query.data == "settings:diff":
        await query.edit_message_text("أرسل الأمر: /set_diff 10")
    elif query.data == "settings:lang":
        await query.edit_message_text("أرسل الأمر: /set_lang ar أو /set_lang fr")
    elif query.data.startswith("txpage:"):
        _, date_str, filter_type, page = query.data.split(":")
        await show_date_report(update, context, date_str, filter_type=filter_type, page=int(page))

def main() -> None:
    """تشغيل البوت"""
    # إنشاء التطبيق
    application = Application.builder().token(BOT_TOKEN).build()

    # إعداد معالج المحادثة
    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start), CommandHandler("report", start)],
        states={
            WAITING_FOR_REPORT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_report)
            ],
            WAITING_FOR_MORE_REPORT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_more_report),
                CommandHandler("done", done_command)
            ],
            WAITING_FOR_PREVIOUS_BALANCE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_previous_balance)
            ],
            WAITING_FOR_CURRENT_BALANCE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, handle_current_balance)
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    # إضافة المعالجات
    application.add_handler(conv_handler)
    application.add_handler(CallbackQueryHandler(button_callback))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("history", show_history))
    application.add_handler(CommandHandler("today", today_command))
    application.add_handler(CommandHandler("export", export_command))
    application.add_handler(CommandHandler("dates", list_dates))
    application.add_handler(CommandHandler("week", weekly_report))
    application.add_handler(CommandHandler("month", monthly_report))
    application.add_handler(CommandHandler("done", done_command))
    application.add_handler(CommandHandler("settings", settings_command))
    application.add_handler(CommandHandler("set_interest", set_interest_command))
    application.add_handler(CommandHandler("set_diff", set_diff_command))
    application.add_handler(CommandHandler("set_lang", set_lang_command))

    # بدء البوت
    print("البوت المحاسبي يعمل بنجاح!")
    application.run_polling()

if __name__ == "__main__":
    main()