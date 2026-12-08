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
        print('2. Looking for products...')  
        page.wait_for_selector(" "a[href*=/products/], timeout=10000)  
        product_links = page.locator(a[href*=/products/]).all()  
        if product_links:  
            first_product = product_links[0]  
            href = first_product.get_attribute('href')  
            print(f'   Found product: {href}')  
            first_product.click()  
            page.wait_for_load_state('networkidle')  
        else:  
            print('   No product links found...')  
            add_buttons = page.locator('button:has-text(Add" to "cart)').all()  
            if not add_buttons:  
                add_buttons = page.locator('button:has-text(Add" to "Cart)').all()  
            if not add_buttons:  
                add_buttons = page.locator('[data-add-to-cart]').all()  
            if add_buttons:  
                add_buttons[0].click()  
                page.wait_for_timeout(1000) 
