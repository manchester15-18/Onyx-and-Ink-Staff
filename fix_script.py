import base64  
t = open('checkout_test.py', 'rb').read()  
t = t.replace(b'wait_for_selector(\'a[href*=/products/]\'', b'wait_for_selector(\" "a[href*=/products/]\)')  
t = t.replace(b'locator(\'a[href*=/products/]\'', b'locator(\a[href*=/products/]\)')  
t = t.replace(b'locator(\'a[href*=\'cart\']\'', b'locator(\a[href*=\cart\]\)')  
t = t.replace(b'locator(\'a[href*=\'checkout\']\'', b'locator(\a[href*=\checkout\]\)')  
open('checkout_test.py', 'wb').write(t)  
print('Fixed') 
