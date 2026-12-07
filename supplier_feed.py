"""Convert an authorized local supplier YML into the MotoX SKS-layout YML."""
import argparse
from decimal import Decimal, InvalidOperation
from pathlib import Path
import os
import re
import tempfile
from urllib.parse import urlsplit
from lxml import etree as XML

ORDER = ('name','purchase_price','price','currencyId','available','quantity','categoryId',
         'vendor','article','model','weight')
MAX_BYTES=100_000_000

def value(x, tag):
    return (x.findtext(tag) or '').strip()

def require(ok, msg):
    if not ok:
        raise ValueError(msg)

def number(s, label, zero=False):
    try:
        d=Decimal(s.replace(' ','').replace(',','.'))
    except InvalidOperation:
        raise ValueError(f'{label}: некоректне число') from None
    require(d.is_finite() and (d >= 0 if zero else d > 0) and len(s)<40,
            f'{label}: некоректне число')
    require(-18<=d.adjusted()<=18, f'{label}: число поза діапазоном')
    return format(d, 'f')

def load(path):
    require(path.stat().st_size <= MAX_BYTES, 'Файл перевищує 100 МБ')
    parser=XML.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=False)
    doc=XML.parse(str(path),parser)
    require(not doc.docinfo.doctype, 'DTD не підтримується')
    return doc.getroot()

def convert(src, dst, min_offers=1):
    require(src.resolve()!=dst.resolve(), 'Вхідний та вихідний файли мають бути різні')
    original=load(src)
    require(original.tag=='yml_catalog', 'Очікується YML: yml_catalog')
    r=XML.Element('yml_catalog')
    if 'date' in original.attrib:
        r.set('date',original.get('date'))
    shop=XML.SubElement(r,'shop')
    XML.SubElement(shop,'name').text=value(original,'shop/name') or 'MOT-O'
    currencies=XML.SubElement(shop,'currencies')
    rates={}
    for c in original.findall('shop/currencies/currency'):
        cid=(c.get('id') or '').strip()
        require(re.fullmatch('[A-Z]{3}',cid) and cid not in rates,'Некоректний або дубльований код валюти')
        rates[cid]=number(c.get('rate') or '',f'Курс {cid}')
        XML.SubElement(currencies,'currency',id=cid,rate=rates[cid])
    require(rates,'Валюти відсутні')
    cats=XML.SubElement(shop,'categories')
    parents={}
    for cat in original.findall('shop/categories/category'):
        cid=(cat.get('id') or '').strip()
        parent=(cat.get('parentId') or '').strip()
        name=(cat.text or '').strip()
        require(cid and cid not in parents and name,'Порожня або дубльована категорія')
        parents[cid]=parent
        out=XML.SubElement(cats,'category',id=cid)
        if parent:
            out.set('parentId',parent)
        out.text=name
    validated=set()
    for cid in parents:
        node=cid
        chain=set()
        while node and node not in validated:
            require(node in parents and node not in chain,'Недійсний parentId або цикл категорій')
            chain.add(node)
            node=parents[node]
        validated.update(chain)
    offers=XML.SubElement(shop,'offers')
    seen=set()
    ids=set()
    records=original.findall('shop/offers/offer')
    require(min_offers>=1 and len(records)>=min_offers,f'Кількість пропозицій нижче порога: {len(records)}')
    for i, x in enumerate(records,1):
        item={k:value(x,k) for k in ORDER}
        item['article']=item['article'] or value(x,'vendorCode')
        sku=item['article']
        require(sku and sku not in seen,f'Позиція {i}: порожній або дубльований артикул')
        seen.add(sku)
        oid=sku if sku.startswith('MO-') else 'MO-'+sku
        require(oid not in ids,f'Позиція {i}: дубльований вихідний ID')
        ids.add(oid)
        require(item['name'] and item['currencyId'] in rates and item['categoryId'] in parents,
                f'Позиція {i}: відсутня назва, валюта або категорія')
        item['price']=number(item['price'], f'Позиція {i}, ціна')
        if item['purchase_price']:
            item['purchase_price']=number(item['purchase_price'], f'Позиція {i}, закупівельна ціна',zero=True)
        availability=item['available'].lower()
        attribute=(x.get('available') or '').strip().lower()
        require(not (availability and attribute and availability!=attribute),f'Позиція {i}: суперечлива наявність')
        item['available']=availability or attribute
        require(item['available'] in ('true','false'),f'Позиція {i}: наявність не визначена')
        if item['quantity']:
            require(re.fullmatch(r'[0-9]+',item['quantity']),f'Позиція {i}: некоректний залишок')
        o=XML.SubElement(offers,'offer',id=oid)
        for tag in ORDER:
            XML.SubElement(o,tag).text=item[tag] or None
        images=set()
        for photo in x.findall('picture'):
            u=(photo.text or '').strip()
            if not u:
                continue
            pu=urlsplit(u)
            require(pu.scheme in ('http','https') and pu.hostname and not pu.username and not pu.password,
                    f'Позиція {i}: некоректне посилання на фото')
            if u not in images:
                XML.SubElement(o,'picture').text=u
                images.add(u)
        XML.SubElement(o,'description').text=value(x,'description') or None

    dst.parent.mkdir(parents=True,exist_ok=True)
    fd, tmp=tempfile.mkstemp(dir=dst.parent,prefix='.feed-',suffix='.xml')
    try:
        with os.fdopen(fd,'wb') as f:
            XML.ElementTree(r).write(f,encoding='UTF-8',xml_declaration=True,pretty_print=True)
        load(Path(tmp))
        os.replace(tmp,dst)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return len(records)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('output',type=Path)
    p.add_argument('--min-offers',type=int,default=1)
    a=p.parse_args()
    try:
        print(f'Записано пропозицій: {convert(a.source,a.output,a.min_offers)}')
    except (OSError, XML.XMLSyntaxError, ValueError) as e:
        p.exit(2,f'XML не оновлено: {e}\n')
