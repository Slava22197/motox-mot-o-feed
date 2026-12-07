import unittest
from pathlib import Path
from mot_o import product, listing, START, safe, write_xml, PHOTO_SEP
from xml.etree import ElementTree as ET
from tempfile import TemporaryDirectory

RAW = (Path(__file__).parent/'sample.html').read_text(encoding='utf-8')
class TestParser(unittest.TestCase):
    def test_card(self):
        x=product(RAW,START+'/test.html','MO-')
        self.assertEqual((x['sku'],x['price'],x['currency'],x['availability']),('MO-Ю0013860','143.64','UAH','in_stock'))
        self.assertEqual(x['brand'],'FADA OEM')
        self.assertTrue(x['image_urls'].endswith('.webp'))
        self.assertIn('Колір',x['attributes'])
        self.assertTrue(x['category'].endswith('JIO'))
    def test_stock_conflict(self):
        self.assertEqual(product(RAW.replace('В наявності','Очікується'),START,'MO-')['availability'],'expected')
    def test_no_guessed_amount(self):
        x=product(RAW.replace('"143.64"','""').replace('143.64 грн.','Ціну уточнюйте'),START,'MO-')
        self.assertEqual(x['price'],'')
    def test_bad_card(self):
        with self.assertRaises(ValueError):
            product('<html><h1>Перевірка</h1></html>',START,'MO-')
        with self.assertRaises(ValueError):
            product(RAW.replace(' Ю0013860</span>',' Ю0013861</span>'),START,'MO-')
    def test_listing(self):
        raw='<div id="content"><div class="product-layout"><div class="name"><a href="/test.html">x</a><a href="https://example.net/">y</a></div></div></div><ul class="pagination"><a href="/zapchasti/?page=2">2</a><a href="/zapchasti/?page=90">90</a></ul>'
        self.assertEqual(listing(raw,START),(['https://mot-o.com/test.html'],START+'/?page=2'))
    def test_photo_order_and_xml_tags(self):
        row=product(RAW,START+'/test.html','MO-')
        photos=row['image_urls'].split(PHOTO_SEP)
        self.assertEqual(len(photos),3)
        self.assertIn('IMG_1440-900x900',photos[0])
        self.assertTrue(photos[1].endswith('test-image-2.jpg'))
        self.assertTrue(photos[2].endswith('test-image-3.webp'))
        with TemporaryDirectory() as d:
            dst=Path(d)/'test.xml'
            self.assertEqual(write_xml(dst,[row]),1)
            imgs=[node.text for node in ET.parse(dst).findall('.//picture')]
            self.assertEqual(imgs,photos)
            root=ET.parse(dst).getroot()
            self.assertEqual([e.tag for e in root.find('shop')],['name','currencies','categories','offers'])
            offer=root.find('.//offer')
            self.assertEqual(offer.attrib,{'id':'MO-Ю0013860'})
            self.assertEqual([e.tag for e in offer],['name','purchase_price','price','currencyId','available','quantity',
                       'categoryId','vendor','article','model','weight','picture','picture','picture','description'])
            self.assertEqual(offer.findtext('currencyId'),'UAH')
            self.assertEqual(offer.findtext('available'),'true')
            self.assertEqual(offer.findtext('quantity'),'')
            self.assertIsNotNone(root.find(".//category[@parentId]"))
            previous=dst.read_bytes()
            self.assertEqual(write_xml(dst,[dict(row,price='')]),0)
            self.assertEqual(dst.read_bytes(),previous)
    def test_export_safe(self):
        self.assertEqual(safe(' =1'),"' =1")
if __name__=='__main__':
    unittest.main()
