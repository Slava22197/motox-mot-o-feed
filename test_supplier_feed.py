from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from lxml.etree import XMLSyntaxError
from supplier_feed import ORDER, convert, load

SAMPLE='''<yml_catalog date="2026-12-07 05:00"><shop><name>Test</name>
<currencies><currency id="UAH" rate="1"/></currencies>
<categories><category id="1">Parts</category><category id="2" parentId="1">Chain</category></categories>
<offers><offer id="1" available="true"><name>Chain &amp; sprocket</name><price>38,50</price>
<categoryId>2</categoryId><currencyId>UAH</currencyId><vendorCode>C-1</vendorCode>
<picture>https://example.com/1.jpg</picture><picture>https://example.com/2.jpg</picture>
<picture>https://example.com/1.jpg</picture><picture>https://example.com/3.jpg</picture>
</offer></offers></shop></yml_catalog>'''

class SupplierTest(unittest.TestCase):
    def setUp(self):
        d=TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.input=Path(d.name)/'input.xml'
        self.output=Path(d.name)/'products.xml'
        self.input.write_text(SAMPLE,encoding='utf-8')
    def test_schema_and_gallery(self):
        self.assertEqual(convert(self.input,self.output),1)
        doc=load(self.output)
        offer=doc.find('.//offer')
        self.assertEqual(offer.get('id'),'MO-C-1')
        self.assertEqual(list(dict.fromkeys(e.tag for e in offer)),list(ORDER)+['picture','description'])
        self.assertEqual(offer.findtext('price'),'38.50')
        self.assertEqual(offer.findtext('quantity'),'')
        self.assertEqual(offer.findtext('purchase_price'),'')
        self.assertEqual([e.text.rsplit('/',1)[-1] for e in offer.findall('picture')],['1.jpg','2.jpg','3.jpg'])
    def test_bad_rows_do_not_replace_feed(self):
        for bad in [SAMPLE.replace('38,50','NaN'), SAMPLE.replace('parentId="1"','parentId="2"'),
                    SAMPLE.replace('available="true"',''), SAMPLE.replace('</offers>', SAMPLE[SAMPLE.index('<offer id='):SAMPLE.index('</offers>')]+'</offers>')]:
            with self.subTest():
                self.output.write_text('previous')
                self.input.write_text(bad)
                with self.assertRaises(ValueError):
                    convert(self.input,self.output)
                self.assertEqual(self.output.read_text(),'previous')
    def test_minimum(self):
        self.output.write_text('previous')
        with self.assertRaises(ValueError): convert(self.input,self.output,2)
        self.assertEqual(self.output.read_text(),'previous')
    def test_truncated(self):
        self.output.write_text('previous')
        self.input.write_text(SAMPLE[:-12])
        with self.assertRaises(XMLSyntaxError): convert(self.input,self.output)
        self.assertEqual(self.output.read_text(),'previous')
