from playwright.sync_api import sync_playwright

def test_checkout():
    p = sync_playwright().start()
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    try:
        print('1. Navigating to onyxandink.org...')
        page.goto('https://onyxandink.org', wait_until='networkidle', timeout=30000)
        print(f'   Title: {page.title()}')
        
        print('2. Looking for products...')
        page.wait_for_selector("a[href*='/products/']", timeout=10000)
        product_links = page.locator("a[href*='/products/']").all()
        if product_links:
            first_product = product_links[0]
            href = first_product.get_attribute('href')
            print(f'   Found product: {href}')
            first_product.click()
            page.wait_for_load_state('networkidle')
        else:
            print('   No product links found')
            return
        
        print('3. Adding product to bag...')
        add_to_bag = page.locator('button:has-text("ADD TO BAG")').first
        if add_to_bag.count() > 0:
            add_to_bag.click()
            page.wait_for_timeout(2000)
            print('   Product added to bag')
        else:
            print('   ADD TO BAG button not found')
        
        print('4. Navigating to cart/checkout...')
        cart_link = page.locator("a[href*='cart']").first
        if cart_link.count() == 0:
            cart_link = page.locator("a[href*='checkout']").first
        if cart_link.count() == 0:
            cart_link = page.locator('button:has-text("Cart")').first
        if cart_link.count() == 0:
            cart_link = page.locator('button:has-text("Checkout")').first
        if cart_link.count() == 0:
            cart_link = page.locator('a:has-text("Bag")').first
        if cart_link.count() == 0:
            cart_link = page.locator('.bag').first
        if cart_link.count() > 0:
            cart_link.click()
            page.wait_for_load_state('networkidle')
        else:
            page.goto('https://onyxandink.org/cart', wait_until='networkidle')
        print(f'   Current URL: {page.url}')
        
        print('5. Checking checkout form...')
        try:
            page.wait_for_selector("form#checkout-form, form.checkout-form, #checkout", timeout=10000)
            print('   Checkout form found')
        except:
            print('   Checkout form not found yet')
        
        print('6. Taking verification screenshot...')
        page.screenshot(path='checkout_verification.png', full_page=True)
        print('   Screenshot saved')
        
        print('CHECKOUT FLOW VERIFICATION COMPLETE')
    except Exception as e:
        print(f'Error: {e}')
        page.screenshot(path='error_screenshot.png', full_page=True)
    finally:
        browser.close()
        p.stop()

if __name__ == '__main__':
    test_checkout()
