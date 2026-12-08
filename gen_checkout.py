import base64  
script = b'''from playwright.sync_api import sync_playwright  
import time  
  
def test_checkout():  
    p = sync_playwright().start()  
    browser = p.chromium.launch(headless=False, slow_mo=500)  
    page = browser.new_page()  
    try:  
        print('1. Navigating to onyxandink.org...')  
        page.goto('https://onyxandink.org', wait_until='networkidle')  
        print(f'   Title: {page.title()}') 
