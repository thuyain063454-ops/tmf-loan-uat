from datetime import datetime
import sqlite3
from tkinter import messagebox, ttk
import customtkinter as ctk
from dateutil.relativedelta import relativedelta

ctk.set_appearance_mode("Light")
ctk.set_default_color_theme("blue")

DB_PATH = "data/tmf_database.db"

PRODUCT_CONFIG = {
    "Hire Purchase": {
        "method": "EMI",
        "terms": {
            "3 Yr (36 Months)": {"months": 36, "rate": 24.0, "service_pct": 1.0},
            "4 Yr (48 Months)": {"months": 48, "rate": 25.0, "service_pct": 1.0},
            "5 Yr (60 Months)": {"months": 60, "rate": 26.0, "service_pct": 1.0},
        },
        "default_term": "3 Yr (36 Months)",
        "has_down_payment": True,
        "down_payments": ["40%", "50%"],
        "sale_commission_pct": 1.0,
    },
    "Staff Loan": {
        "method": "EMI",
        "terms": {
            "1.5 Yr (18 Months)": {
                "months": 18,
                "rate": 18.0,
                "service_pct": 1.0,
            },
        },
        "default_term": "1.5 Yr (18 Months)",
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Business Loan": {
        "method": "BULLET",
        "terms": {
            "1 Yr (12 Months)": {"months": 12, "rate": 24.0, "service_pct": 1.0},
            "2 Yr (24 Months)": {"months": 24, "rate": 26.0, "service_pct": 2.0},
            "3 Yr (36 Months)": {"months": 36, "rate": 28.0, "service_pct": 3.0},
        },
        "default_term": "1 Yr (12 Months)",
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "SME Financing (Secured)": {
        "method": "BULLET",
        "terms": {
            "1 Yr (12 Months)": {"months": 12, "rate": 18.0, "service_pct": 1.0},
        },
        "default_term": "1 Yr (12 Months)",
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "SME Financing (Unsecured)": {
        "method": "BULLET",
        "terms": {
            "1 Yr (12 Months)": {"months": 12, "rate": 24.0, "service_pct": 1.0},
        },
        "default_term": "1 Yr (12 Months)",
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Agri Financing (Secured)": {
        "method": "BULLET",
        "terms": {
            "1 Yr (12 Months)": {"months": 12, "rate": 18.0, "service_pct": 1.0},
        },
        "default_term": "1 Yr (12 Months)",
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Agri Financing (Unsecured)": {
        "method": "BULLET",
        "terms": {
            "1 Yr (12 Months)": {"months": 12, "rate": 24.0, "service_pct": 1.0},
        },
        "default_term": "1 Yr (12 Months)",
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Invoice Financing": {
        "method": "BULLET",
        "terms": {
            "3 Months": {"months": 3, "rate": 24.0, "service_pct": 1.0},
            "4 Months": {"months": 4, "rate": 24.0, "service_pct": 1.0},
            "5 Months": {"months": 5, "rate": 24.0, "service_pct": 1.0},
            "6 Months": {"months": 6, "rate": 24.0, "service_pct": 1.0},
        },
        "default_term": "3 Months",
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Project Loan": {
        "method": "BULLET",
        "terms": {
            "1 Yr (12 Months)": {"months": 12, "rate": 28.0, "service_pct": 1.0},
            "2 Yr (24 Months)": {"months": 24, "rate": 28.0, "service_pct": 2.0},
            "3 Yr (36 Months)": {"months": 36, "rate": 28.0, "service_pct": 3.0},
            "4 Yr (48 Months)": {"months": 48, "rate": 28.0, "service_pct": 4.0},
            "5 Yr (60 Months)": {"months": 60, "rate": 28.0, "service_pct": 5.0},
        },
        "default_term": "1 Yr (12 Months)",
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
}

DOC_FEE = 5000.00
STAMP_DUTY_PCT = 0.5
PENALTY_RATE_YEARLY = 3.50


class TMFApp(ctk.CTk):

  def __init__(self):
    super().__init__()

    self.title("Treasure Millions Finance (TMF) - Loan Management System")
    self.geometry("1180x800")

    self.header = ctk.CTkLabel(
        self,
        text="Treasure Millions Finance (TMF) - Loan Management System",
        font=ctk.CTkFont(size=21, weight="bold"),
    )
    self.header.pack(pady=(12, 4))

    self.tabview = ctk.CTkTabview(self, width=1140, height=720)
    self.tabview.pack(pady=8, padx=16, fill="both", expand=True)

    self.tab_customer = self.tabview.add(
        "1. Customer Registration (Application Form)"
    )
    self.tab_calc = self.tabview.add("2. Loan Calculator & Schedule")

    self.fields = {}
    self.build_customer_tab()
    self.build_calculator_tab()

  def add_entry(self, parent, row, col_offset, key, label_text, width=250):
    ctk.CTkLabel(
        parent, text=label_text, anchor="w", font=ctk.CTkFont(size=12)
    ).grid(row=row, column=col_offset, padx=(12, 6), pady=5, sticky="w")
    ent = ctk.CTkEntry(parent, width=width, font=ctk.CTkFont(size=12))
    ent.grid(row=row, column=col_offset + 1, padx=(6, 16), pady=5, sticky="w")
    self.fields[key] = ent

  def add_combo(
      self, parent, row, col_offset, key, label_text, values, width=250
  ):
    ctk.CTkLabel(
        parent, text=label_text, anchor="w", font=ctk.CTkFont(size=12)
    ).grid(row=row, column=col_offset, padx=(12, 6), pady=5, sticky="w")
    cb = ctk.CTkComboBox(
        parent, values=values, width=width, font=ctk.CTkFont(size=12)
    )
    cb.set(values[0])
    cb.grid(row=row, column=col_offset + 1, padx=(6, 16), pady=5, sticky="w")
    self.fields[key] = cb

  # ---------------------------------------------------------
  # Tab 1: Customer Registration (4-Page Loan Application Form)
  # ---------------------------------------------------------
  def build_customer_tab(self):
    top_frame = ctk.CTkFrame(self.tab_customer, fg_color="#eef3fa")
    top_frame.pack(fill="x", padx=12, pady=(6, 4))

    self.aml_var = ctk.IntVar(value=0)
    self.kyc_var = ctk.IntVar(value=0)

    ctk.CTkCheckBox(
        top_frame,
        text="AML/CFT စစ်ဆေးပြီး",
        variable=self.aml_var,
        font=ctk.CTkFont(size=13, weight="bold"),
    ).pack(side="left", padx=20, pady=8)
    ctk.CTkCheckBox(
        top_frame,
        text="KYC စစ်ဆေးပြီး",
        variable=self.kyc_var,
        font=ctk.CTkFont(size=13, weight="bold"),
    ).pack(side="left", padx=20, pady=8)

    sub_tabs = ctk.CTkTabview(self.tab_customer)
    sub_tabs.pack(fill="both", expand=True, padx=10, pady=4)

    t_app = sub_tabs.add("၁။ လျှောက်ထားသူ")
    t_co = sub_tabs.add("၂။ ပူးတွဲလျှောက်ထားသူ")
    t_guar = sub_tabs.add("၃။ အာမခံသူ (၁) & (၂)")
    t_loan_req = sub_tabs.add("၄။ ချေးငွေနှင့် အခြားချေးငွေ")

    self.build_person_subtab(t_app, "app", "ချေးငွေလျှောက်ထားသူ *")
    self.build_person_subtab(t_co, "co", "ပူးတွဲလျှောက်ထားသူ (ရှိပါက)")

    # Guarantors (Page 3)
    g_frame = ctk.CTkScrollableFrame(t_guar)
    g_frame.pack(fill="both", expand=True, padx=6, pady=6)

    ctk.CTkLabel(
        g_frame,
        text="အာမခံသူ (၁)",
        font=ctk.CTkFont(size=14, weight="bold"),
        text_color="#1f538d",
    ).grid(row=0, column=0, columnspan=2, padx=12, pady=(8, 4), sticky="w")
    ctk.CTkLabel(
        g_frame,
        text="အာမခံသူ (၂)",
        font=ctk.CTkFont(size=14, weight="bold"),
        text_color="#1f538d",
    ).grid(row=0, column=2, columnspan=2, padx=12, pady=(8, 4), sticky="w")

    g_fields = [
        ("name", "အမည်အပြည့်အစုံ"),
        ("nrc", "NRC/Passport"),
        ("father_name", "အဖအမည်"),
        ("dob", "မွေးသက္ကရာဇ်"),
        ("marital", "အိမ်ထောင်ရှိ/မရှိ"),
        ("job", "အလုပ်အကိုင်"),
        ("addr", "နေရပ်လိပ်စာ"),
        ("phone_mobile", "ဖုန်း (Mobile)"),
        ("phone_viber", "ဖုန်း (Viber)"),
        ("email", "Email Address"),
    ]
    for r, (fkey, flabel) in enumerate(g_fields, start=1):
      if fkey == "marital":
        self.add_combo(
            g_frame, r, 0, f"g1_{fkey}", flabel, ["Single", "Married"]
        )
        self.add_combo(
            g_frame, r, 2, f"g2_{fkey}", flabel, ["Single", "Married"]
        )
      else:
        self.add_entry(g_frame, r, 0, f"g1_{fkey}", flabel)
        self.add_entry(g_frame, r, 2, f"g2_{fkey}", flabel)

    # Loan Request & Existing Loans (Page 3 bottom)
    l_frame = ctk.CTkScrollableFrame(t_loan_req)
    l_frame.pack(fill="both", expand=True, padx=6, pady=6)

    ctk.CTkLabel(
        l_frame,
        text="လျှောက်ထားသည့် ချေးငွေအမျိုးအစား",
        font=ctk.CTkFont(size=14, weight="bold"),
        text_color="#1f538d",
    ).grid(row=0, column=0, columnspan=4, padx=12, pady=(8, 6), sticky="w")

    self.add_combo(
        l_frame,
        1,
        0,
        "req_loan_type",
        "ချေးငွေအမျိုးအစား",
        list(PRODUCT_CONFIG.keys()),
    )
    self.add_entry(l_frame, 1, 2, "req_loan_amount", "လျှောက်ထားသည့် ချေးငွေပမာဏ")
    self.add_entry(l_frame, 2, 0, "req_loan_term", "ချေးယူလိုသည့် သက်တမ်း")
    self.add_entry(l_frame, 2, 2, "req_collateral", "အာမခံပစ္စည်း")

    ctk.CTkLabel(
        l_frame,
        text="အခြားဘဏ်/ငွေရေးကြေးရေးအဖွဲ့အစည်းများထံမှ ချေးငွေရယူထားမှုအခြေအနေ",
        font=ctk.CTkFont(size=14, weight="bold"),
        text_color="#1f538d",
    ).grid(row=3, column=0, columnspan=4, padx=12, pady=(18, 6), sticky="w")

    self.add_entry(l_frame, 4, 0, "ext_bank_name", "ဘဏ်/အဖွဲ့အစည်းအမည်")
    self.add_entry(l_frame, 4, 2, "ext_loan_amount", "ချေးငွေပမာဏ")
    self.add_entry(l_frame, 5, 0, "ext_loan_type", "ချေးငွေအမျိုးအစား")
    self.add_entry(l_frame, 5, 2, "ext_monthly_pay", "လစဉ်ပေးသွင်းရသည့်ငွေ")
    self.add_entry(l_frame, 6, 0, "ext_balance", "ချေးငွေလက်ကျန်ပမာဏ")
    self.add_entry(l_frame, 6, 2, "ext_collateral", "ပေးအပ်ထားသည့် အာမခံပစ္စည်း")

    btn_frame = ctk.CTkFrame(self.tab_customer, fg_color="transparent")
    btn_frame.pack(pady=8)

    ctk.CTkButton(
        btn_frame,
        text="Save Application to Database",
        command=self.save_customer,
        width=240,
        height=38,
        font=ctk.CTkFont(size=14, weight="bold"),
    ).grid(row=0, column=0, padx=10)

    ctk.CTkButton(
        btn_frame,
        text="Clear Form",
        command=self.clear_form,
        width=140,
        height=38,
        fg_color="gray",
        font=ctk.CTkFont(size=14),
    ).grid(row=0, column=1, padx=10)

  def build_person_subtab(self, parent_tab, prefix, title):
    frame = ctk.CTkScrollableFrame(parent_tab)
    frame.pack(fill="both", expand=True, padx=6, pady=6)

    ctk.CTkLabel(
        frame,
        text=f"{title} - ကိုယ်ရေးအချက်အလက်",
        font=ctk.CTkFont(size=14, weight="bold"),
        text_color="#1f538d",
    ).grid(row=0, column=0, columnspan=4, padx=12, pady=(6, 4), sticky="w")

    self.add_entry(frame, 1, 0, f"{prefix}_name", "အမည်အပြည့်အစုံ")
    self.add_entry(frame, 1, 2, f"{prefix}_father_name", "အဖအမည်")
    self.add_entry(frame, 2, 0, f"{prefix}_nrc", "NRC/Passport")
    self.add_entry(frame, 2, 2, f"{prefix}_dob", "မွေးသက္ကရာဇ် (DD/MM/YYYY)")
    self.add_combo(
        frame, 3, 0, f"{prefix}_marital", "အိမ်ထောင် ရှိ/မရှိ", ["Single", "Married"]
    )
    self.add_combo(
        frame, 3, 2, f"{prefix}_house_type", "နေထိုင်သည့်အိမ်", ["ကိုယ်ပိုင်", "အငှား/အခြား"]
    )
    self.add_entry(frame, 4, 0, f"{prefix}_phone_mobile", "ဖုန်း (Mobile)")
    self.add_entry(frame, 4, 2, f"{prefix}_phone_viber", "ဖုန်း (Viber)")
    self.add_entry(frame, 5, 0, f"{prefix}_email", "Email Address")
    self.add_entry(frame, 6, 0, f"{prefix}_current_addr", "လက်ရှိနေရပ်လိပ်စာ")
    self.add_entry(frame, 6, 2, f"{prefix}_permanent_addr", "အမြဲတမ်းနေရပ်လိပ်စာ")

    ctk.CTkLabel(
        frame,
        text="အလုပ်အကိုင်အသေးစိတ်အချက်အလက်များ",
        font=ctk.CTkFont(size=14, weight="bold"),
        text_color="#1f538d",
    ).grid(row=7, column=0, columnspan=4, padx=12, pady=(14, 4), sticky="w")

    self.add_combo(
        frame, 8, 0, f"{prefix}_job_type", "အလုပ်အကိုင်အမျိုးအစား", ["ဝန်ထမ်း", "လုပ်ငန်းရှင်"]
    )
    self.add_combo(
        frame,
        8,
        2,
        f"{prefix}_emp_type",
        "ဝန်ထမ်းဖြစ်ပါက",
        ["-", "အစိုးရဝန်ထမ်း", "ပုဂ္ဂလိကဝန်ထမ်း"],
    )

    self.add_entry(frame, 9, 0, f"{prefix}_biz_name", "လုပ်ငန်းအမည် (လုပ်ငန်းရှင်)")
    self.add_entry(frame, 9, 2, f"{prefix}_biz_license", "လုပ်ငန်းလိုင်စင်အမှတ်")
    self.add_entry(frame, 10, 0, f"{prefix}_biz_type", "လုပ်ငန်းအမျိုးအစား")
    self.add_entry(frame, 10, 2, f"{prefix}_biz_years", "လုပ်ငန်းဆောင်ရွက်ခဲ့သည့်နှစ်")
    self.add_entry(frame, 11, 0, f"{prefix}_biz_staff_count", "ဝန်ထမ်းဦးရေ")
    self.add_entry(frame, 11, 2, f"{prefix}_biz_annual_profit", "တစ်နှစ်အသားတင်အမြတ်")

    self.add_entry(frame, 12, 0, f"{prefix}_emp_name", "အလုပ်ရှင်အမည် (ဝန်ထမ်း)")
    self.add_entry(frame, 12, 2, f"{prefix}_emp_office_addr", "ရုံးလိပ်စာ")
    self.add_entry(frame, 13, 0, f"{prefix}_emp_position", "ရာထူး")
    self.add_entry(frame, 13, 2, f"{prefix}_emp_dept", "ဌာန")
    self.add_entry(frame, 14, 0, f"{prefix}_emp_service_years", "လုပ်သက်")
    self.add_entry(frame, 14, 2, f"{prefix}_emp_salary", "လုပ်ခတစ်လစာ")

  def save_customer(self):
    app_name = self.fields["app_name"].get().strip()
    app_nrc = self.fields["app_nrc"].get().strip()

    if not app_name or not app_nrc:
      messagebox.showwarning(
          "လိုအပ်ချက်", "ကျေးဇူးပြု၍ လျှောက်ထားသူ၏ 'အမည်အပြည့်အစုံ' နှင့် 'NRC/Passport' ကို မဖြစ်မနေ ဖြည့်ပါ။"
      )
      return

    cols = ["aml_cft_checked", "kyc_checked"] + list(self.fields.keys())
    vals = [self.aml_var.get(), self.kyc_var.get()] + [
        w.get().strip() for w in self.fields.values()
    ]

    placeholders = ", ".join(["?"] * len(cols))
    col_names = ", ".join(cols)

    try:
      conn = sqlite3.connect(DB_PATH)
      cursor = conn.cursor()
      cursor.execute(
          f"INSERT INTO customers ({col_names}) VALUES ({placeholders})", vals
      )
      conn.commit()
      conn.close()

      messagebox.showinfo(
          "အောင်မြင်သည်", f"'{app_name}' ၏ ချေးငွေလျှောက်လွှာကို Database ထဲ သိမ်းပြီးပါပြီ။"
      )
      self.clear_form()
    except Exception as e:
      messagebox.showerror("Error", f"ဒေတာသိမ်းရာတွင် အမှားဖြစ်သွားပါသည်:\n{e}")

  def clear_form(self):
    self.aml_var.set(0)
    self.kyc_var.set(0)
    for widget in self.fields.values():
      if isinstance(widget, ctk.CTkEntry):
        widget.delete(0, "end")

  # ---------------------------------------------------------
  # Tab 2: Loan Calculator & Repayment Schedule
  # ---------------------------------------------------------
  def build_calculator_tab(self):
    style = ttk.Style()
    style.theme_use("default")
    style.configure(
        "TMF.Treeview",
        font=("Segoe UI", 12),
        rowheight=34,
        background="#ffffff",
        fieldbackground="#ffffff",
        foreground="#1a1a1a",
    )
    style.configure(
        "TMF.Treeview.Heading",
        font=("Segoe UI", 13, "bold"),
        background="#1f538d",
        foreground="#ffffff",
        padding=(8, 8),
    )
    style.map("TMF.Treeview.Heading", background=[("active", "#163e6c")])

    input_frame = ctk.CTkFrame(self.tab_calc)
    input_frame.pack(pady=8, padx=12, fill="x")

    ctk.CTkLabel(input_frame, text="Product:", font=ctk.CTkFont(size=13)).grid(
        row=0, column=0, padx=10, pady=8, sticky="w"
    )
    self.product_cb = ctk.CTkComboBox(
        input_frame,
        values=list(PRODUCT_CONFIG.keys()),
        width=220,
        font=ctk.CTkFont(size=13),
        command=self.on_product_change,
    )
    self.product_cb.set("Staff Loan")
    self.product_cb.grid(row=0, column=1, padx=10, pady=8)

    ctk.CTkLabel(input_frame, text="Terms:", font=ctk.CTkFont(size=13)).grid(
        row=0, column=2, padx=10, pady=8, sticky="w"
    )
    self.term_cb = ctk.CTkComboBox(
        input_frame,
        values=[],
        width=190,
        font=ctk.CTkFont(size=13),
        command=self.on_term_change,
    )
    self.term_cb.grid(row=0, column=3, padx=10, pady=8)

    ctk.CTkLabel(input_frame, text="Method:", font=ctk.CTkFont(size=13)).grid(
        row=0, column=4, padx=10, pady=8, sticky="w"
    )
    self.method_label = ctk.CTkLabel(
        input_frame,
        text="EMI Method (Reducing)",
        font=ctk.CTkFont(size=13, weight="bold"),
    )
    self.method_label.grid(row=0, column=5, padx=10, pady=8, sticky="w")

    self.amount_label = ctk.CTkLabel(
        input_frame, text="Loan Amount (MMK):", font=ctk.CTkFont(size=13)
    )
    self.amount_label.grid(row=1, column=0, padx=10, pady=8, sticky="w")
    self.amount_entry = ctk.CTkEntry(
        input_frame, width=220, font=ctk.CTkFont(size=13)
    )
    self.amount_entry.insert(0, "3000000")
    self.amount_entry.grid(row=1, column=1, padx=10, pady=8)

    self.dp_label = ctk.CTkLabel(
        input_frame, text="Down Payment:", font=ctk.CTkFont(size=13)
    )
    self.dp_label.grid(row=1, column=2, padx=10, pady=8, sticky="w")
    self.dp_cb = ctk.CTkComboBox(
        input_frame, values=["40%", "50%"], width=190, font=ctk.CTkFont(size=13)
    )
    self.dp_cb.set("40%")
    self.dp_cb.grid(row=1, column=3, padx=10, pady=8)

    ctk.CTkLabel(
        input_frame, text="Start Date:", font=ctk.CTkFont(size=13)
    ).grid(row=1, column=4, padx=10, pady=8, sticky="w")
    self.date_entry = ctk.CTkEntry(
        input_frame, width=170, font=ctk.CTkFont(size=13)
    )
    self.date_entry.insert(0, datetime.today().strftime("%Y-%m-%d"))
    self.date_entry.grid(row=1, column=5, padx=10, pady=8, sticky="w")

    ctk.CTkLabel(
        input_frame,
        text="Interest Rate (% p.a. / p.m.):",
        font=ctk.CTkFont(size=13),
    ).grid(row=2, column=0, padx=10, pady=8, sticky="w")
    self.rate_display = ctk.CTkLabel(
        input_frame,
        text="-",
        font=ctk.CTkFont(size=13, weight="bold"),
        text_color="#1f538d",
    )
    self.rate_display.grid(row=2, column=1, padx=10, pady=8, sticky="w")

    ctk.CTkLabel(
        input_frame, text="Service Charge:", font=ctk.CTkFont(size=13)
    ).grid(row=2, column=2, padx=10, pady=8, sticky="w")
    self.service_display = ctk.CTkLabel(
        input_frame,
        text="-",
        font=ctk.CTkFont(size=13, weight="bold"),
        text_color="#1f538d",
    )
    self.service_display.grid(row=2, column=3, padx=10, pady=8, sticky="w")

    ctk.CTkButton(
        input_frame,
        text="Calculate Schedule",
        command=self.calculate_schedule,
        width=185,
        height=36,
        font=ctk.CTkFont(size=14, weight="bold"),
    ).grid(row=2, column=5, padx=10, pady=8, sticky="w")

    self.summary_box = ctk.CTkFrame(self.tab_calc, fg_color="#eef3fa")
    self.summary_box.pack(pady=6, padx=12, fill="x")

    self.summary_line1 = ctk.CTkLabel(
        self.summary_box,
        text="Loan Limit: -   |   Down Payment: -   |   Monthly Payment: -",
        font=ctk.CTkFont(size=14, weight="bold"),
        text_color="#123a63",
    )
    self.summary_line1.pack(pady=(7, 3))

    self.summary_line2 = ctk.CTkLabel(
        self.summary_box,
        text=(
            "Service Charge: -   |   Sale Commission: -   |   Doc Fee:"
            f" {DOC_FEE:,.2f}   |   Stamp Duty ({STAMP_DUTY_PCT}%): -   |  "
            f" Penalty: {PENALTY_RATE_YEARLY:.2f}% p.a."
        ),
        font=ctk.CTkFont(size=13),
        text_color="#222222",
    )
    self.summary_line2.pack(pady=(3, 7))

    table_frame = ctk.CTkFrame(self.tab_calc)
    table_frame.pack(pady=5, padx=12, fill="both", expand=True)

    columns = (
        "no",
        "due_date",
        "installment",
        "principal",
        "interest",
        "balance",
    )
    self.tree = ttk.Treeview(
        table_frame,
        columns=columns,
        show="headings",
        height=13,
        style="TMF.Treeview",
    )

    headings = {
        "no": "လ (No.)",
        "due_date": "ပြန်ဆပ်ရက်စွဲ (Due Date)",
        "installment": "လစဉ်သွင်းငွေ (Total)",
        "principal": "အရင်း (Principal)",
        "interest": "အတိုး (Interest)",
        "balance": "လက်ကျန်အရင်း (Balance)",
    }

    for col, text in headings.items():
      self.tree.heading(col, text=text)
      anchor = "center" if col in ("no", "due_date") else "e"
      width = 95 if col == "no" else 175
      self.tree.column(col, anchor=anchor, width=width)

    scrollbar = ttk.Scrollbar(
        table_frame, orient="vertical", command=self.tree.yview
    )
    self.tree.configure(yscrollcommand=scrollbar.set)

    self.tree.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    self.on_product_change("Staff Loan")

  def on_product_change(self, selected_product):
    config = PRODUCT_CONFIG.get(selected_product)
    if not config:
      return

    term_list = list(config["terms"].keys())
    self.term_cb.configure(values=term_list)
    self.term_cb.set(config["default_term"])

    if config["method"] == "EMI":
      self.method_label.configure(text="EMI Method (Reducing)")
    else:
      self.method_label.configure(text="Monthly Interest, Principal at Maturity")

    if config["has_down_payment"]:
      self.amount_label.configure(text="Sale Price (MMK):")
      self.dp_label.grid()
      self.dp_cb.configure(values=config["down_payments"])
      self.dp_cb.set(config["down_payments"][0])
      self.dp_cb.grid()
    else:
      self.amount_label.configure(text="Loan Amount (MMK):")
      self.dp_label.grid_remove()
      self.dp_cb.grid_remove()

    self.on_term_change(config["default_term"])

  def on_term_change(self, selected_term):
    product = self.product_cb.get()
    config = PRODUCT_CONFIG.get(product)
    if not config:
      return

    term_info = config["terms"].get(selected_term)
    if not term_info:
      return

    annual_rate = term_info["rate"]
    monthly_rate_pct = annual_rate / 12.0
    service_pct = term_info["service_pct"]

    self.rate_display.configure(
        text=f"{annual_rate:.2f}% p.a. ({monthly_rate_pct:.2f}% / month)"
    )
    self.service_display.configure(text=f"{service_pct:.2f}% (on Loan Limit)")

  def calculate_schedule(self):
    product = self.product_cb.get()
    config = PRODUCT_CONFIG.get(product)
    term_name = self.term_cb.get()
    term_info = config["terms"].get(term_name)

    try:
      raw_amount = float(self.amount_entry.get().replace(",", "").strip())
      start_date = datetime.strptime(self.date_entry.get().strip(), "%Y-%m-%d")
    except ValueError:
      messagebox.showerror(
          "Input Error", "ငွေပမာဏနှင့် ရက်စွဲ (YYYY-MM-DD) များကို မှန်ကန်စွာ ထည့်သွင်းပါ။"
      )
      return

    if raw_amount <= 0:
      messagebox.showwarning("Input Error", "ငွေပမာဏသည် 0 ထက် ကြီးရပါမည်။")
      return

    dp_amount = 0.00
    sale_commission = 0.00
    if config["has_down_payment"]:
      dp_pct = float(self.dp_cb.get().replace("%", "")) / 100.0
      dp_amount = raw_amount * dp_pct
      loan_limit = raw_amount - dp_amount
      sale_commission = raw_amount * (config["sale_commission_pct"] / 100.0)
    else:
      loan_limit = raw_amount

    months = term_info["months"]
    annual_rate = term_info["rate"]
    monthly_rate = (annual_rate / 100.0) / 12.0
    service_pct = term_info["service_pct"]

    service_charge = loan_limit * (service_pct / 100.0)
    stamp_duty = loan_limit * (STAMP_DUTY_PCT / 100.0)

    for row in self.tree.get_children():
      self.tree.delete(row)

    if config["method"] == "EMI":
      emi = (
          loan_limit
          * (monthly_rate * (1 + monthly_rate) ** months)
          / ((1 + monthly_rate) ** months - 1)
      )
      monthly_text = f"Monthly EMI: {emi:,.2f} MMK"

      balance = loan_limit
      for i in range(1, months + 1):
        due_date = (start_date + relativedelta(months=i)).strftime("%Y-%m-%d")
        interest_amt = balance * monthly_rate
        principal_amt = emi - interest_amt
        balance -= principal_amt

        if i == months or abs(balance) < 0.01:
          principal_amt += balance
          balance = 0.00

        self.tree.insert(
            "",
            "end",
            values=(
                i,
                due_date,
                f"{emi:,.2f}",
                f"{principal_amt:,.2f}",
                f"{interest_amt:,.2f}",
                f"{balance:,.2f}",
            ),
        )
    else:
      monthly_interest = loan_limit * monthly_rate
      monthly_text = (
          f"Monthly Interest: {monthly_interest:,.2f} MMK (Principal at"
          " Maturity)"
      )

      for i in range(1, months + 1):
        due_date = (start_date + relativedelta(months=i)).strftime("%Y-%m-%d")
        interest_amt = monthly_interest
        if i < months:
          principal_amt = 0.00
          total_amt = interest_amt
          balance = loan_limit
        else:
          principal_amt = loan_limit
          total_amt = interest_amt + principal_amt
          balance = 0.00

        self.tree.insert(
            "",
            "end",
            values=(
                i,
                due_date,
                f"{total_amt:,.2f}",
                f"{principal_amt:,.2f}",
                f"{interest_amt:,.2f}",
                f"{balance:,.2f}",
            ),
        )

    if config["has_down_payment"]:
      self.summary_line1.configure(
          text=(
              f"Sale Price: {raw_amount:,.2f}   |   Down Payment"
              f" ({self.dp_cb.get()}): {dp_amount:,.2f}   |   Loan Limit:"
              f" {loan_limit:,.2f}   |   {monthly_text}"
          )
      )
    else:
      self.summary_line1.configure(
          text=f"Loan Limit: {loan_limit:,.2f} MMK   |   {monthly_text}"
      )

    self.summary_line2.configure(
        text=(
            f"Service Charge ({service_pct:.0f}%): {service_charge:,.2f}   |  "
            f" Sale Commission: {sale_commission:,.2f}   |   Doc Fee:"
            f" {DOC_FEE:,.2f}   |   Stamp Duty ({STAMP_DUTY_PCT}%):"
            f" {stamp_duty:,.2f}   |   Penalty: {PENALTY_RATE_YEARLY:.2f}% p.a."
        )
    )


if __name__ == "__main__":
  app = TMFApp()
  app.mainloop()
