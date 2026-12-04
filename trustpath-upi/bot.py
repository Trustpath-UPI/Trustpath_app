"""Help assistant: a hand-written knowledge base, plus Claude when an API key is set.

Without a key (or if the call fails) the best matching entry is the answer, so the
demo works offline. The Kannada and Hindi text has not been reviewed by a native speaker.
"""
import importlib.util
import logging
import os
import re

MODEL = "claude-opus-5-5"
LANGS = {"en": "English", "kn": "Kannada", "hi": "Hindi"}
MAX_QUESTION = 300

# screen name in the page -> button label
SCREENS = {
    "help": {"en": "Open: I think I was scammed", "kn": "ತೆರೆಯಿರಿ: ನನಗೆ ವಂಚನೆ ಆಗಿದೆ", "hi": "खोलें: मेरे साथ धोखा हुआ है"},
    "send": {"en": "Open: Send money", "kn": "ತೆರೆಯಿರಿ: ಹಣ ಕಳುಹಿಸಿ", "hi": "खोलें: पैसे भेजें"},
    "scan": {"en": "Open: Scan QR", "kn": "ತೆರೆಯಿರಿ: QR ಸ್ಕ್ಯಾನ್", "hi": "खोलें: QR स्कैन"},
    "history": {"en": "Open: Transactions", "kn": "ತೆರೆಯಿರಿ: ವಹಿವಾಟುಗಳು", "hi": "खोलें: लेनदेन"},
    "money": {"en": "Open: Money", "kn": "ತೆರೆಯಿರಿ: ಹಣ", "hi": "खोलें: पैसे"},
    "home": {"en": "Open: Home", "kn": "ತೆರೆಯಿರಿ: ಮುಖಪುಟ", "hi": "खोलें: होम"},
    "news": {"en": "Open: Fraud news", "kn": "ತೆರೆಯಿರಿ: ವಂಚನೆ ಸುದ್ದಿ", "hi": "खोलें: धोखाधड़ी की खबरें"},
    "report": {"en": "Open: Share your story", "kn": "ತೆರೆಯಿರಿ: ನಿಮ್ಮ ಅನುಭವ ಹಂಚಿಕೊಳ್ಳಿ", "hi": "खोलें: अपनी आपबीती बताएँ"},
    "profile": {"en": "Open: You", "kn": "ತೆರೆಯಿರಿ: ನೀವು", "hi": "खोलें: आप"},
}


def entry(topic, keys, screen, en, kn, hi, urgent=False):
    return {"topic": topic, "keys": keys, "screen": screen, "urgent": urgent, "en": en, "kn": kn, "hi": hi}


# A key with spaces matches when every word of it is in the question.
KB = [
    # ---- something has already happened ----
    entry("lost_phone", ["lost phone", "stolen phone", "phone stolen", "ಫೋನ್ ಕಳೆದು", "फोन खो", "फोन चोरी"], "help",
          "Block your SIM with your mobile operator, ask your bank to freeze UPI, and change your PINs. If money has moved, call 1930.",
          "ನಿಮ್ಮ ಮೊಬೈಲ್ ಕಂಪನಿಯಲ್ಲಿ SIM ಬ್ಲಾಕ್ ಮಾಡಿ, UPI ನಿಲ್ಲಿಸಲು ಬ್ಯಾಂಕಿಗೆ ತಿಳಿಸಿ, PIN ಬದಲಾಯಿಸಿ. ಹಣ ಹೋಗಿದ್ದರೆ 1930 ಗೆ ಕರೆ ಮಾಡಿ.",
          "अपनी मोबाइल कंपनी से SIM बंद कराएँ, बैंक से UPI रोकने को कहें और PIN बदलें। पैसे कट गए हों तो 1930 पर कॉल करें।",
          urgent=True),
    entry("lost_money", ["lost money", "lost rupees", "scammed", "cheated", "stolen", "debited", "money gone", "money deducted",
                         "sent scammer", "paid scammer", "sent fraud", "paid fraud", "fraud happened", "fraud occurred", "hacked",
                         "ಹಣ ಕಳೆದು", "ಹಣ ಹೋಗಿದೆ", "ವಂಚನೆ ಆಗಿದೆ", "ಮೋಸ ಹೋದೆ", "पैसे कट", "पैसे चले", "धोखा हुआ", "ठगी"], "help",
          "Act now:\n1. Call 1930, the cyber fraud helpline. Faster calls give a better chance of stopping the money.\n"
          "2. Call your bank and ask it to block UPI and the account.\n3. Report at cybercrime.gov.in.\n"
          "4. Keep the transaction ID, screenshots and messages.\nDo not pay anyone who offers to get your money back.",
          "ಈಗಲೇ ಮಾಡಿ:\n1. ಸೈಬರ್ ವಂಚನೆ ಸಹಾಯವಾಣಿ 1930 ಗೆ ಕರೆ ಮಾಡಿ. ಬೇಗ ಕರೆ ಮಾಡಿದರೆ ಹಣ ತಡೆಯುವ ಸಾಧ್ಯತೆ ಹೆಚ್ಚು.\n"
          "2. ಬ್ಯಾಂಕಿಗೆ ಕರೆ ಮಾಡಿ UPI ಮತ್ತು ಖಾತೆ ಬ್ಲಾಕ್ ಮಾಡಿಸಿ.\n3. cybercrime.gov.in ನಲ್ಲಿ ದೂರು ನೀಡಿ.\n"
          "4. ವಹಿವಾಟು ID, ಸ್ಕ್ರೀನ್‌ಶಾಟ್ ಮತ್ತು ಸಂದೇಶಗಳನ್ನು ಇಟ್ಟುಕೊಳ್ಳಿ.\nಹಣ ವಾಪಸ್ ಕೊಡಿಸುತ್ತೇನೆ ಎನ್ನುವವರಿಗೆ ಹಣ ನೀಡಬೇಡಿ.",
          "अभी करें:\n1. साइबर धोखाधड़ी हेल्पलाइन 1930 पर कॉल करें। जल्दी कॉल करने से पैसे रुकने की संभावना बढ़ती है।\n"
          "2. बैंक को कॉल करके UPI और खाता ब्लॉक कराएँ।\n3. cybercrime.gov.in पर शिकायत करें।\n"
          "4. लेनदेन ID, स्क्रीनशॉट और संदेश संभालकर रखें।\nपैसे वापस दिलाने का दावा करने वाले को कुछ न दें।",
          urgent=True),
    # ---- common scam patterns ----
    entry("otp", ["otp", "pin", "cvv", "password", "ಒಟಿಪಿ", "ओटीपी", "पिन"], "help",
          "Never share your OTP or UPI PIN with anyone, even someone claiming to be from your bank. Hang up. "
          "If you already shared it, change your UPI PIN, call your bank, and call 1930.",
          "ನಿಮ್ಮ OTP ಅಥವಾ UPI PIN ಯಾರಿಗೂ ಹೇಳಬೇಡಿ, ಬ್ಯಾಂಕಿನವರು ಎಂದರೂ ಸಹ. ಕರೆ ಕಟ್ ಮಾಡಿ. "
          "ಈಗಾಗಲೇ ಹೇಳಿದ್ದರೆ UPI PIN ಬದಲಾಯಿಸಿ, ಬ್ಯಾಂಕಿಗೆ ಮತ್ತು 1930 ಗೆ ಕರೆ ಮಾಡಿ.",
          "अपना OTP या UPI PIN किसी को न बताएँ, चाहे वह खुद को बैंक से बताए। कॉल काट दें। "
          "अगर बता चुके हैं तो UPI PIN बदलें, बैंक को और 1930 पर कॉल करें।"),
    entry("screen_share", ["screen", "anydesk", "teamviewer", "remote", "ಸ್ಕ್ರೀನ್", "स्क्रीन"], "help",
          "Do not share your screen or install remote-access apps for a caller. Hang up, uninstall the app, change your PINs, and call 1930 if money moved.",
          "ಕರೆ ಮಾಡಿದವರಿಗಾಗಿ ಸ್ಕ್ರೀನ್ ಹಂಚಬೇಡಿ ಅಥವಾ ರಿಮೋಟ್ ಆ್ಯಪ್ ಹಾಕಬೇಡಿ. ಕರೆ ಕಟ್ ಮಾಡಿ, ಆ್ಯಪ್ ತೆಗೆದುಹಾಕಿ, PIN ಬದಲಾಯಿಸಿ, ಹಣ ಹೋಗಿದ್ದರೆ 1930 ಗೆ ಕರೆ ಮಾಡಿ.",
          "कॉल करने वाले के कहने पर स्क्रीन साझा न करें और रिमोट ऐप न डालें। कॉल काटें, ऐप हटाएँ, PIN बदलें और पैसे कटे हों तो 1930 पर कॉल करें।"),
    entry("arrest_call", ["arrest", "police", "cbi", "customs", "parcel", "court", "ಬಂಧನ", "ಪೊಲೀಸ್", "गिरफ्तार", "पुलिस"], "help",
          "This is a scam. Police, CBI and courts do not arrest anyone over a video call or ask for money to close a case. Hang up, tell someone you trust, and call 1930.",
          "ಇದು ವಂಚನೆ. ಪೊಲೀಸ್, CBI ಮತ್ತು ನ್ಯಾಯಾಲಯ ವಿಡಿಯೋ ಕರೆಯಲ್ಲಿ ಬಂಧಿಸುವುದಿಲ್ಲ, ಪ್ರಕರಣ ಮುಗಿಸಲು ಹಣ ಕೇಳುವುದಿಲ್ಲ. ಕರೆ ಕಟ್ ಮಾಡಿ, ನಂಬಿಕಸ್ಥರಿಗೆ ತಿಳಿಸಿ, 1930 ಗೆ ಕರೆ ಮಾಡಿ.",
          "यह धोखा है। पुलिस, CBI और अदालत वीडियो कॉल पर गिरफ्तार नहीं करते और केस बंद करने के पैसे नहीं माँगते। कॉल काटें, किसी भरोसेमंद को बताएँ और 1930 पर कॉल करें।"),
    entry("refund", ["refund", "reward", "cashback", "lottery", "prize", "receive money scan", "ರೀಫಂಡ್", "ಬಹುಮಾನ", "रिफंड", "इनाम", "लॉटरी"], "help",
          "A refund or reward that asks you to pay, scan a code or enter your PIN is a scam. You never need a PIN to receive money.",
          "ಹಣ ಕಟ್ಟಲು, ಕೋಡ್ ಸ್ಕ್ಯಾನ್ ಮಾಡಲು ಅಥವಾ PIN ಹಾಕಲು ಕೇಳುವ ರೀಫಂಡ್ ಅಥವಾ ಬಹುಮಾನ ವಂಚನೆ. ಹಣ ಪಡೆಯಲು PIN ಬೇಕಿಲ್ಲ.",
          "जो रिफंड या इनाम पैसे भरने, कोड स्कैन करने या PIN डालने को कहे, वह धोखा है। पैसे पाने के लिए PIN नहीं लगता।"),
    entry("fake_app", ["apk", "rto", "challan", "install", "electricity bill disconnect", "kyc", "link", "ಲಿಂಕ್", "ಚಲನ್", "लिंक", "चालान"], "news",
          "Do not install apps or open links sent over WhatsApp or SMS, including KYC, challan or power-cut messages. Use only the official app store. "
          "If you installed one, uninstall it, change your PINs from another phone, and call 1930 if money moved.",
          "WhatsApp ಅಥವಾ SMS ನಲ್ಲಿ ಬಂದ ಆ್ಯಪ್ ಅಥವಾ ಲಿಂಕ್ ತೆರೆಯಬೇಡಿ (KYC, ಚಲನ್, ವಿದ್ಯುತ್ ಕಡಿತ ಸಂದೇಶಗಳು ಸೇರಿ). ಅಧಿಕೃತ ಆ್ಯಪ್ ಸ್ಟೋರ್ ಮಾತ್ರ ಬಳಸಿ. "
          "ಹಾಕಿದ್ದರೆ ತೆಗೆದುಹಾಕಿ, ಬೇರೆ ಫೋನಿನಿಂದ PIN ಬದಲಾಯಿಸಿ, ಹಣ ಹೋಗಿದ್ದರೆ 1930 ಗೆ ಕರೆ ಮಾಡಿ.",
          "WhatsApp या SMS से आए ऐप या लिंक न खोलें (KYC, चालान, बिजली कटने वाले संदेश भी)। सिर्फ़ आधिकारिक ऐप स्टोर इस्तेमाल करें। "
          "डाल चुके हैं तो हटाएँ, दूसरे फोन से PIN बदलें और पैसे कटे हों तो 1930 पर कॉल करें।"),
    entry("job_invest_scam", ["job offer", "part time", "task earn", "double money", "guaranteed return", "ಕೆಲಸ", "नौकरी"], "news",
          "Offers that promise easy earnings or doubled money, then ask you to pay first, are scams. Do not send anything. Report it to 1930 or cybercrime.gov.in.",
          "ಸುಲಭ ಆದಾಯ ಅಥವಾ ಹಣ ದುಪ್ಪಟ್ಟು ಎಂದು ಮೊದಲು ಹಣ ಕೇಳುವುದು ವಂಚನೆ. ಏನನ್ನೂ ಕಳುಹಿಸಬೇಡಿ. 1930 ಅಥವಾ cybercrime.gov.in ಗೆ ತಿಳಿಸಿ.",
          "आसान कमाई या पैसे दोगुने का वादा करके पहले पैसे माँगना धोखा है। कुछ न भेजें। 1930 या cybercrime.gov.in पर बताएँ।"),
    # ---- limits ----
    entry("advice", ["invest", "stock", "share market", "mutual fund", "which loan", "crypto", "ಹೂಡಿಕೆ", "निवेश"], None,
          "I can't give financial advice. Please ask your bank or a SEBI-registered adviser. I can help with using this app and staying safe from fraud.",
          "ನಾನು ಹಣಕಾಸು ಸಲಹೆ ನೀಡಲಾರೆ. ನಿಮ್ಮ ಬ್ಯಾಂಕ್ ಅಥವಾ SEBI ನೋಂದಾಯಿತ ಸಲಹೆಗಾರರನ್ನು ಕೇಳಿ. ಆ್ಯಪ್ ಬಳಕೆ ಮತ್ತು ವಂಚನೆಯಿಂದ ಸುರಕ್ಷತೆಗೆ ನಾನು ಸಹಾಯ ಮಾಡಬಲ್ಲೆ.",
          "मैं वित्तीय सलाह नहीं दे सकता। अपने बैंक या SEBI-पंजीकृत सलाहकार से पूछें। मैं ऐप चलाने और धोखे से बचने में मदद कर सकता हूँ।"),
    # ---- finding things in the app ----
    entry("risk", ["why paused", "why blocked", "why warning", "payment paused", "payment blocked", "risk score", "protect", "ಅಪಾಯ", "ತಡೆ", "रोका", "जोखिम"], "history",
          "Every payment gets a risk score from 0 to 100. Under 30 is allowed, 30-54 warns, 55-74 pauses for a check, 75 or more is not sent. "
          "The screen lists the reasons, such as a first-time payee, a large amount or a call in progress.",
          "ಪ್ರತಿ ಪಾವತಿಗೆ 0 ರಿಂದ 100 ಅಪಾಯ ಅಂಕ ಸಿಗುತ್ತದೆ. 30 ಕ್ಕಿಂತ ಕಡಿಮೆ ಅನುಮತಿ, 30-54 ಎಚ್ಚರಿಕೆ, 55-74 ಪರಿಶೀಲನೆಗೆ ನಿಲುಗಡೆ, 75 ಅಥವಾ ಹೆಚ್ಚು ಆದರೆ ಕಳುಹಿಸುವುದಿಲ್ಲ. "
          "ಕಾರಣಗಳು ಪರದೆಯಲ್ಲಿ ಕಾಣುತ್ತವೆ: ಹೊಸ ಪಾವತಿದಾರ, ದೊಡ್ಡ ಮೊತ್ತ, ಕರೆ ನಡೆಯುತ್ತಿರುವುದು.",
          "हर भुगतान को 0 से 100 का जोखिम अंक मिलता है। 30 से कम मंज़ूर, 30-54 चेतावनी, 55-74 जाँच के लिए रोक, 75 या ज़्यादा हो तो भेजा नहीं जाता। "
          "कारण स्क्रीन पर दिखते हैं, जैसे नया प्राप्तकर्ता, बड़ी रकम या चालू कॉल।"),
    entry("pay", ["send money", "how pay", "pay someone", "pay anyone", "transfer", "ಹಣ ಕಳುಹಿಸ", "पैसे भेज"], "send",
          "Tap Pay anyone on Home, enter the UPI ID and amount, read the payee rating, then enter your UPI PIN.",
          "ಮುಖಪುಟದಲ್ಲಿ 'ಯಾರಿಗಾದರೂ ಪಾವತಿಸಿ' ಒತ್ತಿ, UPI ID ಮತ್ತು ಮೊತ್ತ ಹಾಕಿ, ಪಾವತಿದಾರರ ರೇಟಿಂಗ್ ಓದಿ, ನಂತರ UPI PIN ಹಾಕಿ.",
          "होम पर 'किसी को भी भुगतान करें' दबाएँ, UPI ID और रकम डालें, प्राप्तकर्ता की रेटिंग पढ़ें, फिर UPI PIN डालें।"),
    entry("request_money", ["request money", "ask money", "collect money", "ಹಣ ಕೇಳ", "पैसे मँग", "पैसे मांग"], "home",
          "Tap Request money on Home and enter the person's UPI ID and the amount. Requests sent to you appear on Home.",
          "ಮುಖಪುಟದಲ್ಲಿ 'Request money' ಒತ್ತಿ, ವ್ಯಕ್ತಿಯ UPI ID ಮತ್ತು ಮೊತ್ತ ಹಾಕಿ. ನಿಮಗೆ ಬಂದ ವಿನಂತಿಗಳು ಮುಖಪುಟದಲ್ಲಿ ಕಾಣುತ್ತವೆ.",
          "होम पर 'Request money' दबाएँ, व्यक्ति की UPI ID और रकम डालें। आपको मिली माँगें होम पर दिखती हैं।"),
    entry("scan", ["scan", "qr", "ಸ್ಕ್ಯಾನ್", "स्कैन"], "scan",
          "Use Scan QR on Home. Check the name and UPI ID before paying. Scanning a code is for paying, never for receiving money.",
          "ಮುಖಪುಟದಲ್ಲಿ 'QR ಸ್ಕ್ಯಾನ್' ಬಳಸಿ. ಪಾವತಿಸುವ ಮೊದಲು ಹೆಸರು ಮತ್ತು UPI ID ನೋಡಿ. ಕೋಡ್ ಸ್ಕ್ಯಾನ್ ಹಣ ಕೊಡಲು ಮಾತ್ರ, ಪಡೆಯಲು ಅಲ್ಲ.",
          "होम पर 'QR स्कैन' इस्तेमाल करें। भुगतान से पहले नाम और UPI ID जाँचें। कोड स्कैन पैसे देने के लिए होता है, पाने के लिए नहीं।"),
    entry("history", ["history", "transaction", "receipt", "past payment", "ಇತಿಹಾಸ", "ರಸೀದಿ", "इतिहास", "रसीद"], "history",
          "Open Transactions to see past payments. Tap one to see its receipt and transaction ID.",
          "ಹಿಂದಿನ ಪಾವತಿಗಳನ್ನು 'ವಹಿವಾಟುಗಳು' ನಲ್ಲಿ ನೋಡಿ. ರಸೀದಿ ಮತ್ತು ವಹಿವಾಟು ID ಗೆ ಒಂದನ್ನು ಒತ್ತಿ.",
          "पुराने भुगतान 'लेनदेन' में देखें। रसीद और लेनदेन ID के लिए किसी एक पर दबाएँ।"),
    entry("balance", ["balance", "bank account", "add bank", "link bank", "ಬ್ಯಾಲೆನ್ಸ್", "ಖಾತೆ", "बैलेंस", "खाता"], "money",
          "Open Money to check a bank balance or add another bank account. Your UPI PIN is needed.",
          "ಬ್ಯಾಲೆನ್ಸ್ ನೋಡಲು ಅಥವಾ ಇನ್ನೊಂದು ಬ್ಯಾಂಕ್ ಖಾತೆ ಸೇರಿಸಲು 'ಹಣ' ತೆರೆಯಿರಿ. UPI PIN ಬೇಕು.",
          "बैलेंस देखने या दूसरा बैंक खाता जोड़ने के लिए 'पैसे' खोलें। UPI PIN लगेगा।"),
    entry("bills", ["recharge", "bill", "electricity", "fastag", "dth", "ರೀಚಾರ್ಜ್", "ಬಿಲ್", "रीचार्ज", "बिल"], "home",
          "Mobile recharge, DTH, electricity, FASTag and other bills are under Recharge & pay bills on Home.",
          "ಮೊಬೈಲ್ ರೀಚಾರ್ಜ್, DTH, ವಿದ್ಯುತ್, FASTag ಮತ್ತು ಇತರ ಬಿಲ್‌ಗಳು ಮುಖಪುಟದ 'ರೀಚಾರ್ಜ್ ಮತ್ತು ಬಿಲ್ ಪಾವತಿ' ನಲ್ಲಿವೆ.",
          "मोबाइल रीचार्ज, DTH, बिजली, FASTag और दूसरे बिल होम के 'रीचार्ज और बिल भुगतान' में हैं।"),
    entry("change_pin", ["change pin", "forgot pin", "reset pin", "new pin", "PIN ಬದಲ", "PIN ಮರೆತ", "PIN बदल", "PIN भूल"], "profile",
          "Change your UPI PIN under You > Change PIN. If you forgot it, log out and tap Forgot PIN? on the login screen.",
          "'ನೀವು' > 'PIN ಬದಲಾಯಿಸಿ' ನಲ್ಲಿ UPI PIN ಬದಲಾಯಿಸಿ. ಮರೆತಿದ್ದರೆ ಲಾಗ್ ಔಟ್ ಆಗಿ ಲಾಗಿನ್ ಪರದೆಯಲ್ಲಿ 'Forgot PIN?' ಒತ್ತಿ.",
          "'आप' > 'PIN बदलें' में UPI PIN बदलें। भूल गए हों तो लॉग आउट करके लॉगिन स्क्रीन पर 'Forgot PIN?' दबाएँ।"),
    entry("language", ["language", "kannada", "hindi", "english", "ಭಾಷೆ", "भाषा"], "profile",
          "Choose English, Kannada or Hindi under You > Language.",
          "'ನೀವು' > 'ಭಾಷೆ' ನಲ್ಲಿ English, ಕನ್ನಡ ಅಥವಾ हिन्दी ಆರಿಸಿ.",
          "'ನೀವು' > 'भाषा' में English, ಕನ್ನಡ या हिन्दी चुनें।"),
    entry("trusted", ["trusted", "family member", "senior", "ನಂಬಿಕಸ್ಥ", "भरोसेमंद"], "profile",
          "A trusted person is a family member or friend who can be called to check risky payments. Users above 60 must add one before paying.",
          "ನಂಬಿಕಸ್ಥ ವ್ಯಕ್ತಿ ಎಂದರೆ ಅಪಾಯದ ಪಾವತಿ ಪರಿಶೀಲಿಸಲು ಕರೆ ಮಾಡಬಹುದಾದ ಕುಟುಂಬದವರು ಅಥವಾ ಸ್ನೇಹಿತರು. 60 ಮೇಲ್ಪಟ್ಟವರು ಪಾವತಿಗೆ ಮೊದಲು ಸೇರಿಸಬೇಕು.",
          "भरोसेमंद व्यक्ति वह परिवारजन या दोस्त है जिसे जोखिम वाले भुगतान की जाँच के लिए कॉल किया जा सके। 60 से ऊपर वालों को भुगतान से पहले जोड़ना ज़रूरी है।"),
    entry("report", ["report", "complain", "share story", "ದೂರು", "ವರದಿ", "शिकायत", "रिपोर्ट"], "report",
          "To warn others, share your story on the Share your story screen. For an official complaint, call 1930 or use cybercrime.gov.in.",
          "ಇತರರನ್ನು ಎಚ್ಚರಿಸಲು ನಿಮ್ಮ ಅನುಭವ ಹಂಚಿಕೊಳ್ಳಿ. ಅಧಿಕೃತ ದೂರಿಗೆ 1930 ಗೆ ಕರೆ ಮಾಡಿ ಅಥವಾ cybercrime.gov.in ಬಳಸಿ.",
          "दूसरों को सावधान करने के लिए अपनी आपबीती साझा करें। आधिकारिक शिकायत के लिए 1930 पर कॉल करें या cybercrime.gov.in पर जाएँ।"),
]
TOPICS = {e["topic"]: e for e in KB}

DEFAULT = {
    "en": "I can help you find things in this app, spot scams such as OTP requests or fake refunds, and act if money is lost. Try asking about one of these, or call 1930.",
    "kn": "ಆ್ಯಪ್‌ನಲ್ಲಿ ಆಯ್ಕೆಗಳನ್ನು ಹುಡುಕಲು, OTP ಅಥವಾ ನಕಲಿ ರೀಫಂಡ್‌ನಂತಹ ವಂಚನೆ ಗುರುತಿಸಲು, ಹಣ ಹೋದರೆ ಏನು ಮಾಡಬೇಕು ಎಂದು ನಾನು ಸಹಾಯ ಮಾಡುತ್ತೇನೆ. ಅಥವಾ 1930 ಗೆ ಕರೆ ಮಾಡಿ.",
    "hi": "मैं ऐप में विकल्प ढूँढने, OTP या नकली रिफंड जैसे धोखे पहचानने और पैसे कटने पर क्या करें, इसमें मदद कर सकता हूँ। या 1930 पर कॉल करें।",
}

SYSTEM = (
    "You are the help assistant inside TrustPath UPI, a hackathon prototype of a UPI payments app in India. "
    "Help with finding features in this app, recognising scams, and what to do after fraud.\n"
    "Rules:\n"
    "- Use the notes below for anything about this app. Do not invent screens or features.\n"
    "- If money, a PIN, an OTP or a device may be compromised, say to call the 1930 helpline and the bank, and report at cybercrime.gov.in.\n"
    "- Never ask for a PIN, OTP, card or account number. Give no financial or investment advice.\n"
    "- You cannot see the user's account or make payments.\n"
    "- Reply in plain text without markdown, in simple words, under 100 words.\n"
    "Notes:\n" + "\n".join(f"- {e['topic']}: {e['en']}" for e in KB)
)


def has_key(word, text):
    # English words match from the start of a word ("install" -> "installed", not "pin" in "shopping").
    if word.isascii():
        return re.search(r"\b" + re.escape(word), text) is not None
    return word in text


def match(question):
    """Best knowledge-base entry for a question, or None."""
    text = question.lower()
    best, best_score = None, (False, 0)
    for e in KB:
        score = sum(len(k) for k in e["keys"] if all(has_key(w, text) for w in k.lower().split()))
        if score and (e["urgent"], score) > best_score:
            best, best_score = e, (e["urgent"], score)
    return best


def redact(text):
    """Hide runs of 4+ digits (PINs, OTPs, card, account and phone numbers) before text leaves the server."""
    return re.sub(r"\d(?:[ -]?\d){3,}", lambda m: m[0] if m[0] == "1930" else "[number]", text)


def ai_ready():
    return bool(os.environ.get("ANTHROPIC_API_KEY")) and importlib.util.find_spec("anthropic") is not None


def ai_answer(history, question, lang):
    """Ask Claude. Returns None on any problem so the caller can use the knowledge base."""
    try:
        import anthropic

        client = anthropic.Anthropic(timeout=20.0, max_retries=0)
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=4000,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM + f"\nAnswer in {LANGS[lang]}.",
            messages=history + [{"role": "user", "content": redact(question)}],
        )
        if response.stop_reason == "refusal":
            return None
        return "".join(b.text for b in response.content if b.type == "text").strip() or None
    except Exception:  # no network, bad key, old SDK: the demo must still answer
        logging.getLogger(__name__).warning("AI answer failed", exc_info=True)
        return None


def reply(question, lang="en", topic=None, history=None, use_ai=False):
    """Return {answer, ai, screen, label}. `history` is a list this function appends to."""
    lang = lang if lang in LANGS else "en"
    found = TOPICS.get(topic) or match(question)
    text = ai_answer(list(history or []), question, lang) if use_ai else None
    ai = text is not None
    if ai and history is not None:
        history += [{"role": "user", "content": redact(question)}, {"role": "assistant", "content": text}]
        del history[:-6]  # last three exchanges
    screen = found["screen"] if found else None
    return {
        "answer": text or (found or DEFAULT)[lang],
        "ai": ai,
        "screen": screen,
        "label": SCREENS[screen][lang] if screen else None,
    }
