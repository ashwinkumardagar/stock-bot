import json
import os
import threading
import traceback
import gspread
import telebot
from flask import Flask
from fpdf import FPDF

# --- 1. KEEP-ALIVE WEB SERVER ---
# This tiny web server keeps free cloud hosts from putting the bot to sleep
app = Flask(__name__)

@app.route('/')
def home():
    return "🤖 Stock Manager Bot is awake and running 24/7!", 200

def run_web_server():
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)

# Launch the web server in a background thread
threading.Thread(target=run_web_server, daemon=True).start()

# --- 2. LOAD CLOUD SECRETS ---
try:
    creds_json = os.environ.get('SHEET_CREDS')
    TELEGRAM_TOKEN = os.environ.get('TELEGRAM_TOKEN')
    
    if not creds_json or not TELEGRAM_TOKEN:
        raise ValueError("Missing environment variables!")
        
    creds_dict = json.loads(creds_json)
except Exception as e:
    raise RuntimeError(f"❌ Configuration Error: Please check SHEET_CREDS and TELEGRAM_TOKEN in your cloud dashboard. Details: {e}")

# --- 3. CONNECT TO GOOGLE SHEETS ---
gc = gspread.service_account_from_dict(creds_dict)
try:
    sheet = gc.open('My Stock Update').sheet1
except Exception as e:
    print("❌ Could not open sheet 'My Stock Update'. Check name and sharing permissions.")
    raise

# --- 4. BOT & MEMORY SETUP ---
bot = telebot.TeleBot(TELEGRAM_TOKEN)
user_state = {}

# --- 5. HELPER FUNCTIONS ---
def ensure_headers():
    first_row = sheet.row_values(1)
    if not first_row:
        sheet.append_row(["Product", "IN", "OUT", "Total"])

def generate_pdf_report(data_records):
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Arial", 'B', 16)
    pdf.cell(190, 10, "Complete Inventory Report", 0, 1, 'C')
    pdf.ln(5)
    
    pdf.set_font("Arial", 'B', 11)
    pdf.cell(60, 10, "Product", 1)
    pdf.cell(40, 10, "Last IN", 1)
    pdf.cell(40, 10, "Last OUT", 1)
    pdf.cell(50, 10, "Total Stock", 1, 1)
    
    pdf.set_font("Arial", '', 11)
    for row in data_records:
        vals = list(row.values())
        item = str(vals[0]) if len(vals) > 0 else "Unknown"
        stock_in = str(vals[1]) if len(vals) > 1 else "0"
        stock_out = str(vals[2]) if len(vals) > 2 else "0"
        total = str(vals[3]) if len(vals) > 3 else "0"
        
        pdf.cell(60, 10, item, 1)
        pdf.cell(40, 10, stock_in, 1)
        pdf.cell(40, 10, stock_out, 1)
        pdf.cell(50, 10, total, 1, 1)
        
    pdf_path = "stock_report.pdf"
    pdf.output(pdf_path)
    return pdf_path

def get_formatted_stock():
    ensure_headers()
    records = sheet.get_all_records()
    if not records:
        return "📦 Your stock sheet is currently empty.", []
    
    msg = "📦 *CURRENT STOCK SUMMARY*\n" + "-"*32 + "\n"
    for row in records:
        vals = list(row.values())
        if len(vals) >= 4:
            msg += f"▪️ *{vals[0]}* — IN: {vals[1]} | OUT: {vals[2]} | *Total: {vals[3]}*\n"
        elif len(vals) >= 2:
            msg += f"▪️ *{vals[0]}*: {vals[1]}\n"
            
    return msg, records

def modify_stock(item_name, qty_change, action_type):
    ensure_headers()
    records = sheet.get_all_records()
    cell_row = None
    current_in = 0
    current_out = 0
    current_total = 0
    
    for idx, row in enumerate(records):
        vals = list(row.values())
        if len(vals) > 0 and str(vals[0]).strip().lower() == item_name.strip().lower():
            cell_row = idx + 2
            try:
                current_in = int(vals[1]) if len(vals) > 1 and str(vals[1]).isdigit() else 0
                current_out = int(vals[2]) if len(vals) > 2 and str(vals[2]).isdigit() else 0
                current_total = int(vals[3]) if len(vals) > 3 and str(vals[3]).isdigit() else 0
            except (ValueError, IndexError):
                pass
            break
            
    if not cell_row:
        if action_type == 'OUT':
            return f"❌ Cannot remove stock: Item *{item_name.title()}* does not exist in your sheet yet."
        
        new_in = qty_change
        new_out = 0
        new_total = qty_change
        sheet.append_row([item_name.title(), new_in, new_out, new_total])
        return f"✨ New Item Created!\nAdded *{item_name.title()}* ➡️ IN: *{new_in}* | Total: *{new_total}*"
        
    if action_type == 'IN':
        new_in = qty_change
        new_out = current_out
        new_total = current_total + qty_change
        sheet.update(range_name=f'B{cell_row}:D{cell_row}', values=[[new_in, new_out, new_total]])
        return f"✅ Updated *{item_name.title()}*!\nIN: *{new_in}* | Total: {current_total} ➡️ *{new_total}*"
        
    elif action_type == 'OUT':
        new_in = current_in
        new_out = qty_change
        new_total = max(0, current_total - qty_change)
        sheet.update(range_name=f'B{cell_row}:D{cell_row}', values=[[new_in, new_out, new_total]])
        return f"✅ Updated *{item_name.title()}*!\nOUT: *{new_out}* | Total: {current_total} ➡️ *{new_total}*"
        
    elif action_type == 'WHOLE':
        new_total = qty_change
        sheet.update_acell(f'D{cell_row}', new_total)
        return f"✅ Updated *{item_name.title()}*!\nTotal set to: *{new_total}*"

# --- 6. TELEGRAM MESSAGE HANDLERS ---
@bot.message_handler(func=lambda message: True)
def handle_messages(message):
    chat_id = message.chat.id
    text = message.text.strip()
    print(f"📩 Incoming Message from {chat_id}: '{text}'")
    
    state = user_state.get(chat_id, {"step": "IDLE"})
    
    try:
        if text.lower() in ['hey', 'hi', 'menu', 'hello', 'start', '/start', '/menu']:
            user_state[chat_id] = {"step": "MAIN_MENU"}
            menu_text = (
                "👋 *Welcome to Stock Manager Bot!*\n\n"
                "Reply with a number:\n"
                "1️⃣ *Update Stock*\n"
                "2️⃣ *Print Stock as Output*\n"
                "3️⃣ *Get PDF Report*"
            )
            bot.send_message(chat_id, menu_text, parse_mode="Markdown")
            
        elif state["step"] == "MAIN_MENU":
            if text == "1":
                user_state[chat_id] = {"step": "UPDATE_SUBMENU"}
                sub_text = (
                    "🔄 *Select Update Type:*\n\n"
                    "Reply with a number:\n"
                    "1️⃣ *Stock In* (Add incoming items)\n"
                    "2️⃣ *Stock Out* (Remove outgoing items)\n"
                    "3️⃣ *Update Whole* (Set exact count)"
                )
                bot.send_message(chat_id, sub_text, parse_mode="Markdown")
            elif text == "2":
                msg, _ = get_formatted_stock()
                bot.send_message(chat_id, msg, parse_mode="Markdown")
                user_state[chat_id] = {"step": "IDLE"}
            elif text == "3":
                bot.send_message(chat_id, "⏳ Generating PDF Report, please wait...")
                _, records = get_formatted_stock()
                if not records:
                    bot.send_message(chat_id, "📦 Your sheet is empty! Add some items first.")
                else:
                    pdf_path = generate_pdf_report(records)
                    with open(pdf_path, 'rb') as f:
                        bot.send_document(chat_id, f, caption="📊 *Here is your Complete Inventory Report.*", parse_mode="Markdown")
                user_state[chat_id] = {"step": "IDLE"}
            else:
                bot.send_message(chat_id, "❌ Invalid option. Type *hey* or */menu* for options.", parse_mode="Markdown")
                
        elif state["step"] == "UPDATE_SUBMENU":
            action_map = {"1": "IN", "2": "OUT", "3": "WHOLE"}
            if text in action_map:
                user_state[chat_id] = {
                    "step": "AWAITING_ITEM_DETAILS",
                    "action": action_map[text]
                }
                action_name = {"IN": "Stock In", "OUT": "Stock Out", "WHOLE": "Set Exact Total"}[action_map[text]]
                prompt_text = (
                    f"📝 *Mode: {action_name}*\n\n"
                    "Send items one by one like this:\n"
                    "`apples 50`\n"
                    "`grapes 50`\n\n"
                    "👉 When finished, type *done* to exit!"
                )
                bot.send_message(chat_id, prompt_text, parse_mode="Markdown")
            else:
                bot.send_message(chat_id, "❌ Invalid option. Type *hey* to restart.", parse_mode="Markdown")
                
        elif state["step"] == "AWAITING_ITEM_DETAILS":
            if text.lower() == 'done':
                user_state[chat_id] = {"step": "IDLE"}
                bot.send_message(chat_id, "✅ *Finished updating stock!* Type *hey* or */menu* anytime.", parse_mode="Markdown")
                return
                
            parts = text.rsplit(' ', 1)
            if len(parts) == 2 and parts[1].isdigit():
                item_name = parts[0].strip()
                qty = int(parts[1])
                action = state["action"]
                
                result_msg = modify_stock(item_name, qty, action)
                followup_msg = f"{result_msg}\n\n👉 Send next item or type *done* to finish."
                bot.send_message(chat_id, followup_msg, parse_mode="Markdown")
            else:
                bot.send_message(
                    chat_id, 
                    "⚠️ *Invalid format!*\nSend `item count` (e.g., `apples 50`) or type *done* to finish.",
                    parse_mode="Markdown"
                )
                
        else:
            bot.send_message(chat_id, "🤖 I didn't catch that. Type *hey* or */start* to open the menu!", parse_mode="Markdown")
            
    except Exception as e:
        print("\n❌ ERROR PROCESSING MESSAGE:")
        traceback.print_exc()
        bot.send_message(chat_id, "⚠️ An error occurred while processing your request.")

# --- 7. START POLLING ---
print("🚀 Continuous Stock Bot is LIVE on Cloud Server!")
bot.infinity_polling()
