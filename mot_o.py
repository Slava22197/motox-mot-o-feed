"""MOT-O.COM → CSV, XLSX, SQLite. Python 3.10+."""
import argparse
import csv
import json
import re
import sqlite3
import sys
import time
import hashlib
from xml.etree import ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html import unescape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urldefrag, parse_qs
from urllib.request import build_opener, HTTPRedirectHandler, Request
from urllib.robotparser import RobotFileParser

from lxml import html
from openpyxl import Workbook

BASE = 'https://mot-o.com'
START = BASE + '/zapchasti'
BOT = 'MotoXCatalog'
CL = "contains(concat(' ',normalize-space(@class),' '),' %s ')"
PHOTO_SEP = '; '
FIELDS = ('sku','source_sku','name','brand','price','currency','availability','availability_raw',
          'description','attributes','category','image_urls','url','observed_at','model','weight')

class Stop(Exception):
    pass

def source(url, base=BASE):
    try:
        clean = urldefrag(urljoin(base, url))[0]
        p = urlsplit(clean)
        if p.scheme == 'https' and p.netloc == 'mot-o.com':
            return clean
    except (ValueError, TypeError):
        pass
    return None

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class Fetch:
    def __init__(self, delay):
        self.last = 0
        self.delay = max(3, delay)
        self.opener = build_opener(NoRedirect())
        self.robot = RobotFileParser()
        robots = self.get(BASE + '/robots.txt', check=False)
        if not re.search(r'(?im)^\s*user-agent:', robots):
            raise Stop('robots.txt не вдалося підтвердити; сканування зупинено.')
        self.robot.parse(robots.splitlines())
        self.delay = max(self.delay, self.robot.crawl_delay(BOT) or 0)

    def get(self, url, check=True):
        for _ in range(5):
            if not source(url) or (check and not self.robot.can_fetch(BOT, url)):
                raise Stop(f'URL поза дозволеним обходом: {url}')
            time.sleep(max(0, self.delay - (time.monotonic()-self.last)))
            self.last = time.monotonic()
            req = Request(url, headers={'User-Agent': BOT + '/0.1',
                            'Accept': 'text/html,text/plain;q=0.9','Accept-Language':'uk'})
            try:
                with self.opener.open(req, timeout=25) as response:
                    if response.headers.get('cf-mitigated') == 'challenge':
                        raise Stop('Сайт запитав перевірку Cloudflare. Обхід не виконується.')
                    blob = response.read(12_000_001)
                    if len(blob) > 12_000_000:
                        raise Stop('Сторінка перевищила ліміт розміру.')
                    data = blob.decode(response.headers.get_content_charset() or 'utf-8', errors='replace')
                    if re.search(r'<title>\s*(?:Just a moment|Attention Required)', data, re.I):
                        raise Stop('Сайт показав сторінку перевірки Cloudflare. Обхід не виконується.')
                    return data
            except HTTPError as exc:
                if exc.code in (301,302,303,307,308):
                    url = source(exc.headers.get('Location', ''), url)
                    if not url:
                        raise Stop('Перенаправлення за межі mot-o.com.')
                    continue
                if exc.headers.get('cf-mitigated') == 'challenge':
                    raise Stop(f'Cloudflare зупинив запит (HTTP {exc.code}). Обхід не виконується.')
                raise Stop(f'HTTP {exc.code}: {url}. Сканування зупинено без повторних запитів.')
            except URLError as exc:
                raise Stop(f'Мережева помилка: {exc.reason}')
        raise Stop('Забагато перенаправлень.')

def norm(s):
    return ' '.join(unescape(str(s or '')).split())

def t(node):
    return norm(node.text_content())

def field(doc, xpath):
    values = doc.xpath(xpath)
    return t(values[0]) if values else ''

def json_objects(obj):
    if isinstance(obj, list):
        for item in obj:
            yield from json_objects(item)
    elif isinstance(obj, dict):
        yield obj
        yield from json_objects(obj.get('@graph', []))

def photo_urls(doc, structured, url):
    """Main shot and the visible product gallery in DOM order, never related products."""
    gallery = doc.xpath('//*[' + CL % 'lightgallery-product-images' + ']')
    photos = []
    def clean(value):
        if not isinstance(value,str) or not value.strip():
            return None
        candidate=source(value.strip(),url)
        if candidate and re.search(r'\.(?:webp|jpe?g|png|avif|gif)$',urlsplit(candidate).path,re.I):
            if not re.search(r'no[_-]?image|placeholder|loading',urlsplit(candidate).path,re.I):
                return candidate
        return None
    def key(candidate):
        path = urlsplit(candidate).path.casefold()
        # Same photo can appear as a larger cache file, thumbnail or WebP conversion.
        path = re.sub(r'\.(jpe?g|png|avif|gif)\.webp$',r'.\1',path)
        return re.sub(r'-\d+x\d+(?=\.[^./]+$)','',path).replace('/image/cache/','/image/')
    keys=set()
    def add(value):
        candidate=clean(value)
        if candidate and key(candidate) not in keys:
            keys.add(key(candidate))
            photos.append(candidate)
    for g in gallery:
        for item in g.xpath('.//*[@data-src or @data-large or @data-zoom-image or self::a[@href] or self::img]'):
            # A linked full-size image takes precedence over its child thumbnail.
            if item.tag == 'img' and any(clean(a.get('href') or a.get('data-src')) for a in item.xpath('ancestor::a')):
                continue
            for k in ('data-zoom-image','data-large','href','data-src','src'):
                v=item.get(k)
                if clean(v):
                    add(v)
                    break
    if isinstance(structured,(str,dict)):
        structured=[structured]
    for item in structured or []:
        add((item.get('contentUrl') or item.get('url')) if isinstance(item,dict) else item)
    return photos

def product(raw, url, prefix):
    doc = html.fromstring(raw)
    data = []
    for script in doc.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            data.extend(json_objects(json.loads(script)))
        except ValueError:
            continue
    p = next((o for o in data if 'Product' in ([o.get('@type')] if isinstance(o.get('@type'),str) else o.get('@type') or [])), {})
    offer = p.get('offers') or {}
    if isinstance(offer, list):
        offer = offer[0] if len(offer) == 1 else {}
    if not isinstance(offer, dict):
        offer = {}
    name = field(doc, '//h1') or norm(p.get('name'))
    if not p and not doc.xpath('//*[' + CL % 'product-sku' + ']'):
        raise ValueError('Не схоже на картку товару')
    sku_html = field(doc, '//*[' + CL % 'product-sku' + ']/span[1]')
    sku_json = norm(p.get('sku'))
    if sku_html and sku_json and sku_html != sku_json:
        raise ValueError('Розбіжність артикулу в картці та JSON-LD')
    sku = sku_html or sku_json
    if not sku or not name:
        raise ValueError('Відсутній артикул або назва')
    raw_stock = field(doc, '//*[' + CL % 'product-stock' + ']/span[1]')
    raw_key = raw_stock.casefold()
    schema_status = norm(offer.get('availability')).rsplit('/',1)[-1]
    availability = {'InStock':'in_stock','OutOfStock':'out_of_stock','SoldOut':'out_of_stock',
                    'PreOrder':'preorder','BackOrder':'expected','Discontinued':'discontinued'}.get(schema_status,'unknown')
    if raw_key in ('в наявності','є в наявності','в наличии'):
        availability = 'in_stock'
    elif 'очікує' in raw_key or 'ожида' in raw_key:
        availability = 'expected'
    elif 'немає' in raw_key or 'нет в нал' in raw_key or 'відсут' in raw_key:
        availability = 'out_of_stock'
    elif 'передзамов' in raw_key or 'предзаказ' in raw_key:
        availability = 'preorder'
    price = norm(offer.get('price'))
    currency = norm(offer.get('priceCurrency'))
    if not price:
        visible = field(doc, '//*[' + CL % 'product-price' + '][1]')
        amounts = re.findall(r'\d+(?:[ .]\d{3})*(?:[.,]\d{1,2})?', visible)
        if len(amounts) == 1 and re.search(r'грн|UAH|₴',visible,re.I):
            price, currency = amounts[0].replace(' ', '').replace(',', '.'), 'UAH'
    if price:
        try:
            d = Decimal(price)
            price = format(d.quantize(Decimal('0.01')), 'f') if d.is_finite() and d > 0 and currency else ''
        except InvalidOperation:
            price = ''
    attrs = {}
    for row in doc.xpath('//*[@id="tab-specification"]//tr[td[2]]'):
        k, v = [t(x) for x in row.xpath('./td')[:2]]
        if k and v:
            attrs[k] = v if k not in attrs or v == attrs[k] else attrs[k]+' | '+v
    breadcrumbs = [t(x) for x in doc.xpath('//ul[' + CL % 'breadcrumb' + ']/li')]
    crumbs = [x for x in breadcrumbs[1:] if x and x != name]
    photos = photo_urls(doc, p.get('image'), url)
    brand = p.get('brand')
    brand = norm(brand.get('name') if isinstance(brand,dict) else brand)
    desc = field(doc, '//*[@id="tab-description"]') or norm(p.get('description'))
    if '<' in desc:
        desc = norm(html.fromstring('<div>'+desc+'</div>').text_content())
    return dict(zip(FIELDS,(prefix+sku,sku,name,brand,price,currency,availability,raw_stock or schema_status,
                            desc,json.dumps(attrs,ensure_ascii=False), ' > '.join(crumbs),
                            PHOTO_SEP.join(photos),url,datetime.now(timezone.utc).isoformat(timespec='seconds'),norm(p.get('model')),
                            next((v for k,v in attrs.items() if k.casefold() in ('вага','вага, кг','маса, кг','вага (кг)')), ''))))

def listing(raw, url):
    doc = html.fromstring(raw)
    urls = doc.xpath('//*[@id="content"]//*['+CL%'product-layout'+']//*['+CL%'name'+']/a/@href')
    products = list(dict.fromkeys(v for x in urls if (v:=source(x,url))))
    current = int(parse_qs(urlsplit(url).query).get('page',['1'])[0])
    nexts = [v for x in doc.xpath('//*['+CL%'pagination'+']//a/@href') if (v:=source(x,url))
             and urlsplit(v).path.rstrip('/') == urlsplit(url).path.rstrip('/')
             and parse_qs(urlsplit(v).query).get('page') == [str(current+1)]]
    return products, nexts[0] if nexts else None

def safe(value):
    if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@')):
        return "'" + value
    return value

def category_path(row):
    return tuple(x.strip() for x in row['category'].split(' | ',1)[0].split(' > ') if x.strip()) or ('Запчастини',)

def write_xml(path, rows):
    root=ET.Element('yml_catalog',date=datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M'))
    shop=ET.SubElement(root,'shop')
    ET.SubElement(shop,'name').text='MOT-O'
    ET.SubElement(ET.SubElement(shop,'currencies'),'currency',id='UAH',rate='1')
    categories=ET.SubElement(shop,'categories')
    offers=ET.SubElement(shop,'offers')
    paths={category_path(r) for r in rows}
    ids={p:str(int(hashlib.sha256(json.dumps(p,ensure_ascii=False).encode()).hexdigest()[:12],16)+1)
         for path in paths for k in range(1,len(path)+1) if (p:=path[:k])}
    for p in sorted(ids,key=lambda p:(len(p),p)):
        e=ET.SubElement(categories,'category',id=ids[p])
        if len(p)>1:
            e.set('parentId',ids[p[:-1]])
        e.text=p[-1]
    for row in rows:
        if not row['price'] or row['currency'] != 'UAH' or row['availability']=='unknown':
            continue
        o=ET.SubElement(offers,'offer',id=row['sku'])
        for name,value in [('name',row['name']),('purchase_price',''),('price',row['price']),
                           ('currencyId',row['currency']),('available',str(row['availability']=='in_stock').lower()),
                           ('quantity',''),('categoryId',ids[category_path(row)]),('vendor',row['brand']),
                           ('article',row['source_sku']),('model',row.get('model','')),('weight',row.get('weight',''))]:
            ET.SubElement(o,name).text=value
        for img in row['image_urls'].split(PHOTO_SEP):
            if img:
                ET.SubElement(o,'picture').text=img
        ET.SubElement(o,'description').text=row['description']
    ET.indent(root,space='  ')
    tmp=path.with_suffix('.xml.tmp')
    ET.ElementTree(root).write(tmp,encoding='utf-8',xml_declaration=True)
    # Validate before replacing; consumers see either the previous file or a complete new file.
    verified=ET.parse(tmp).getroot().findall('./shop/offers/offer')
    if not verified:
        tmp.unlink(missing_ok=True)
        return 0
    tmp.replace(path)
    return len(verified)

def export(out, rows, issues, changes):
    out.mkdir(parents=True,exist_ok=True)
    specs = [('products',FIELDS,rows),('issues',('url','issue'),issues),
             ('changes',('source_sku','field','before','after','url'),changes)]
    wb = Workbook()
    wb.remove(wb.active)
    for name, fields, data in specs:
        ws = wb.create_sheet(name)
        ws.append(fields)
        with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
            writer = csv.writer(f,delimiter=';')
            writer.writerow(fields)
            for item in data:
                values = [safe(item.get(k,'')) for k in fields]
                writer.writerow(values)
                if name == 'products' and item['price']:
                    values[4] = float(item['price'])
                ws.append([x[:32000] if isinstance(x,str) else x for x in values])
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = ws.dimensions
        for col, width in {'A':22,'B':23,'C':55,'D':23,'E':17,'F':15,'G':22,'H':24}.items():
            ws.column_dimensions[col].width = width
    wb.save(out/'mot-o.xlsx')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--category',default=START)
    parser.add_argument('--url',action='append',default=[],help='URL окремої картки; можна повторювати')
    parser.add_argument('--url-file',type=Path,help='UTF-8, один URL товару на рядок; # — коментар')
    parser.add_argument('--strict-feed',action='store_true',help='не оновлювати XML при неповному зчитуванні списку')
    parser.add_argument('--html',nargs=2,action='append',default=[],metavar=('FILE','URL'),
                        help='офлайн: локальний HTML картки і її вихідна адреса; можна повторювати')
    parser.add_argument('--pages',type=int,default=1)
    parser.add_argument('--limit',type=int,default=12)
    parser.add_argument('--delay',type=float,default=3)
    parser.add_argument('--prefix',default='MO-')
    parser.add_argument('--out',type=Path,default=Path('output'))
    a = parser.parse_args()
    if a.pages < 1 or a.limit < 1:
        parser.error('--pages і --limit мають бути додатними')
    if a.url_file:
        try:
            a.url.extend(x.strip() for x in a.url_file.read_text(encoding='utf-8-sig').splitlines()
                         if x.strip() and not x.lstrip().startswith('#'))
        except OSError as exc:
            parser.error(str(exc))
    a.url=list(dict.fromkeys(a.url))
    if a.strict_feed and (not a.url or a.html or len(a.url)>a.limit):
        parser.error('--strict-feed потребує повного списку URL у межах --limit без --html')
    a.out.mkdir(parents=True,exist_ok=True)
    db = sqlite3.connect(a.out/('offline.sqlite' if a.html else 'catalog.sqlite'))
    db.execute('create table if not exists catalog (sku text primary key, data text not null)')
    rows,issues,changes,seen = [],[],[],{}
    blocked = False

    def add(raw,url):
        try:
            row = product(raw,url,a.prefix)
        except (ValueError, TypeError) as exc:
            issues.append({'url':url,'issue':str(exc)})
            return
        sku = row['source_sku']
        if sku in seen:
            if seen[sku] != url:
                issues.append({'url':url,'issue':f'Дублікат {sku}; перша адреса {seen[sku]}'})
                if row['category']:
                    prior = next(x for x in rows if x['source_sku']==sku)
                    prior['category'] = ' | '.join(dict.fromkeys(filter(None, (prior['category']+' | '+row['category']).split(' | '))))
                    saved = json.loads(db.execute('select data from catalog where sku=?',(sku,)).fetchone()[0])
                    saved['category'] = prior['category']
                    db.execute('update catalog set data=? where sku=?',(json.dumps(saved,ensure_ascii=False),sku))
            return
        seen[sku] = url
        old = db.execute('select data from catalog where sku=?',(sku,)).fetchone()
        before = json.loads(old[0]) if old else {}
        if old:
            for key in ('price','currency','availability'):
                if before.get(key) != row[key] and row[key] not in ('','unknown'):
                    changes.append(dict(source_sku=sku,field=key,before=before.get(key),after=row[key],url=url))
                elif row[key] in ('','unknown'):
                    issues.append(dict(url=url,issue=f'{key}: значення не підтверджено'))
        if not row['price'] or row['availability']=='unknown':
            issues.append(dict(url=url,issue='Ціна або статус відсутні; не імпортувати без перевірки'))
        state = {**row}
        for key in ('price','currency','availability'):
            if state[key] in ('','unknown') and before.get(key) not in ('','unknown',None):
                state[key] = before[key]
        db.execute('insert or replace into catalog values (?,?)',(sku,json.dumps(state,ensure_ascii=False)))
        rows.append(row)
        db.commit()

    try:
        if a.html:
            for fname,url in a.html[:a.limit]:
                if not source(url):
                    parser.error('--html потребує URL з mot-o.com')
                try:
                    add(Path(fname).read_text(encoding='utf-8-sig'),url)
                except OSError as e:
                    issues.append(dict(url=url,issue=str(e)))
        else:
            page = source(a.category)
            if not page:
                parser.error('--category має бути HTTPS-адресою mot-o.com')
            get = Fetch(a.delay).get
            if a.url:
                urls = list(dict.fromkeys(a.url))
                for url in urls[:a.limit]:
                    add(get(url),url)
            else:
                visited = set()
                attempted = set()
                for _ in range(a.pages):
                    if not page or page in visited or len(attempted)>=a.limit:
                        break
                    visited.add(page)
                    urls, next_page = listing(get(page),page)
                    if not urls:
                        raise Stop(f'Не знайдено карток у списку: {page}')
                    for url in urls:
                        if url not in attempted:
                            if len(attempted) >= a.limit:
                                break
                            attempted.add(url)
                            add(get(url),url)
                    page = next_page
    except (Stop, KeyboardInterrupt) as exc:
        blocked = True
        issues.append(dict(url='',issue=str(exc) or 'Зупинено вручну'))
        print(issues[-1]['issue'], file=sys.stderr)
    finally:
        db.commit()
        db.close()
        destination = a.out
        if blocked and (a.out/'mot-o.xlsx').exists():
            destination /= 'partial-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
        if a.strict_feed and (len(rows)!=len(a.url) or issues or any(
                r['currency']!='UAH' or not r['price'] or r['availability']=='unknown' for r in rows)):
            blocked=True
            issues.append(dict(url='',issue='Не всі товари пройшли перевірку; попередній XML залишено.'))
        export(destination,rows,issues,changes)
        if not blocked:
            count=write_xml(a.out/'products.xml',rows)
            if not count:
                blocked=True
                print('XML не оновлено: немає перевірених товарів.',file=sys.stderr)
    print(f'Товарів: {len(rows)}; змін: {len(changes)}; зауважень: {len(issues)}. Папка: {destination}')
    return 2 if blocked or not rows else 0

if __name__ == '__main__':
    sys.exit(main())
