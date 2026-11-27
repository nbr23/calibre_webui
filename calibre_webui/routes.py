from flask import render_template, request, send_from_directory, send_file, \
        jsonify, redirect, url_for, flash, abort
from werkzeug.utils import secure_filename
from urllib.parse import urljoin
from PIL import Image
import hashlib
import os
import re
import shutil
import time
import uuid

from calibre_webui import app
from calibre_webui.cover_placeholder import cover_placeholder_response
from calibre_wrapper.calibredb import CalibreDBW

def flash_error(message):
    return flash(message, app.FLASH['error'])

def flash_warning(message):
    return flash(message, app.FLASH['warning'])

def flash_debug(message):
    return flash(message, app.FLASH['debug'])

def flash_success(message):
    return flash(message, app.FLASH['success'])

def parse_series_index(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 1.0

def format_series_index(value):
    index = parse_series_index(value)
    return '%d' % index if index == int(index) else ('%s' % index)

def display_title(title, series, series_index):
    if not series:
        return title
    return '%s (#%s)' % (title, format_series_index(series_index))

# a ';' is legal inside a Content-Disposition quoted-string, but readers that
# split the header on ';' before parsing parameters then see a filename with no
# extension and reject the download as an unsupported format
RE_FILENAME_INVALID = re.compile(r'[\\/:*?"<>|;\x00-\x1f]')
FILENAME_STEM_MAX_BYTES = 200

def sanitize_filename_component(name):
    cleaned = RE_FILENAME_INVALID.sub('_', name or '')
    encoded = cleaned.encode('utf-8')[:FILENAME_STEM_MAX_BYTES]
    return encoded.decode('utf-8', 'ignore').strip().strip('.').strip()

def safe_download_name(stem, ext, fallback):
    cleaned = sanitize_filename_component(stem)
    if not cleaned:
        return fallback
    return '%s.%s' % (cleaned, ext) if ext else cleaned

def retitle_enabled():
    value = app.config['RETITLE_DOWNLOADS']
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)

def retitle_formats():
    value = app.config['RETITLE_FORMATS']
    if isinstance(value, str):
        value = value.split(',')
    return {fmt.strip().upper() for fmt in value if fmt.strip()}

RETITLE_TEMP_PREFIX = 'retitle_'
RETITLE_TEMP_MAX_AGE = 3600

def retitled_etag(source_stat, title):
    seed = '%s-%s-%s' % (source_stat.st_mtime, source_stat.st_size, title)
    return hashlib.sha1(seed.encode('utf-8')).hexdigest()

def prune_retitled_temps(tmp_dir):
    cutoff = time.time() - RETITLE_TEMP_MAX_AGE
    try:
        entries = list(os.scandir(tmp_dir))
    except OSError:
        return
    for entry in entries:
        if not entry.name.startswith(RETITLE_TEMP_PREFIX):
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                os.remove(entry.path)
        except OSError:
            pass

# API Endpoints

@app.route('/api/books/list')
def get_books():
    page = int(request.args.get('page')) if 'page' in request.args else 1
    search = request.args.get("search").strip().lower() \
            if 'search' in request.args else None
    scope = request.args.get('search_scope').strip() \
            if 'search_scope' in request.args else None
    read_status = request.args.get('read_status', '').strip().lower() or None
    if read_status not in ('read', 'unread', 'dnf'):
        read_status = None
    limit = request.args.get('limit', 21, type=int)
    limit = max(12, min(limit, 120))
    books = app.calibredb_wrap.search_books(search.lower() if search else None,
            scope.lower() if scope else None,
            page=page, limit=limit, read_status=read_status)
    if not books:
        return jsonify([])
    return jsonify([dict(book) for book in books])

@app.route('/api/books/<int:book_id>/formats')
def get_book_formats(book_id):
    return jsonify(app.calibredb_wrap.get_book_formats(book_id))

@app.route('/api/tasks/list')
def get_tasks_list():
    tasks = app.calibredb_wrap.list_tasks()
    return jsonify(tasks)

@app.route('/api/books/scan_pages', methods=['POST'])
def scan_pages():
    app.calibredb_wrap.scan_all_pages()
    return jsonify({'queued': True})

@app.route('/api/tasks/count')
def get_tasks_count():
    return jsonify(app.calibredb_wrap.tasks_count())

@app.route('/api/tasks/clear')
def clear_tasks():
    app.calibredb_wrap.clear_tasks()
    return jsonify({'status': 'ok'})

@app.route('/api/authors/list', defaults={'page': 1})
@app.route('/api/authors/list/<int:page>')
def get_authors_list(page):
    authors = app.calibredb_wrap.list_authors()
    return jsonify(authors)

@app.route('/api/tags/list', defaults={'page': 1})
@app.route('/api/tags/list/<int:page>')
def get_tags_list(page):
    tags = app.calibredb_wrap.list_tags()
    return jsonify(tags)

@app.route('/api/series/list', defaults={'page': 1})
@app.route('/api/series/list/<int:page>')
def get_series_list(page):
    series = app.calibredb_wrap.list_series()
    return jsonify(series)

# File serving

@app.route('/js/<path:path>')
def static_js(path):
    return send_from_directory('static/js', path)

@app.route('/css/<path:path>')
def static_css(path):
    return send_from_directory('static/css', path)

@app.route('/img/<path:path>')
def static_img(path):
    return send_from_directory('static/img', path)

## Views ##

@app.route('/', methods=['GET'])
def index():
    search = request.args.get("search").strip().lower() \
            if 'search' in request.args else None
    scope = request.args.get('search_scope').strip() \
            if 'search_scope' in request.args else None
    read_status = request.args.get('read_status', '').strip().lower() or None
    if read_status not in ('read', 'unread', 'dnf'):
        read_status = None
    return render_template('index.html', search=search,
            scope=scope, read_status=read_status, title='My Books',
            calibre_version=CalibreDBW.get_calibre_version())

# Device Management
@app.route('/devices/list')
def device_list():
    devices = app.database.list_devices()
    url = urljoin(request.host_url, url_for('device_register'))
    return render_template('device_list.html', deviceslist=devices,
            url=url, title='Devices', calibre_version=CalibreDBW.get_calibre_version())

@app.route('/devices/save', methods=['POST'])
def device_save():
    if 'device_id' in request.form and \
            'device_name' in request.form and \
            'device_formats' in request.form:
        uid = request.form.get('device_id')
        name = request.form.get('device_name')
        formats = request.form.get('device_formats')
        book_tags_filters = request.form.get('book_tags_filters', '')
        device = app.database.get_device(uid=uid)
        if not device:
            app.database.add_device(uid=uid, name=name, formats=formats, book_tags_filters=book_tags_filters)
        else:
            app.database.update_device(uid=uid, name=name, formats=formats, book_tags_filters=book_tags_filters)
        flash_success('Device %s saved!' % name)
    else:
        flash_error('Couldn\'t save device')
    return redirect(url_for("device_list"))

@app.route('/devices/edit/<device_id>')
def device_edit(device_id):
    device = app.database.get_device(uid=device_id)
    if not device:
        device = app.database.generate_device(device_id)
    return render_template('activate_device.html', device=device,
            title='Activate Device', calibre_version=CalibreDBW.get_calibre_version())

@app.route('/devices/delete/<device_id>')
def device_delete(device_id):
    device = app.database.get_device(uid=device_id)
    if device:
        app.database.delete_device(device_id)
        flash_success('Device deleted!')
    else:
        flash_error('Device not found')
    return redirect(url_for("device_list"))

# Book feed for reading devices
@app.route('/feeds/')
def device_register():
    uid = app.database.get_new_uid()
    activate_url = '%sdevices/edit/%s' % (request.host_url, uid)
    return render_template('register_device.html', activate_url=activate_url,
            device_id=uid, title='New Device', calibre_version=CalibreDBW.get_calibre_version())

@app.route('/feeds/<device_id>')
@app.route('/feeds/<device_id>/<int:page>')
def device_feed(device_id, page=1):
    device = app.database.get_device(device_id)
    if not device:
        return redirect(url_for("device_register"))
    search = request.args.get('search', '').strip()
    read_status = request.args.get('read_status', '').strip().lower()
    if read_status not in ('all', 'read', 'unread', 'dnf'):
        read_status = 'unread'
    preferred_formats = [fmt.strip().upper() for fmt in (device.formats or '').split(',') if fmt.strip()]
    page_size = 21
    books = app.calibredb_wrap.search_books(search, None, book_format=','.join(preferred_formats),
            page=page, limit=page_size, read_status=read_status, tag_filters=device.book_tags_filters)
    return render_template('feed.html', books=books, title=device.name,
            preferred_formats=preferred_formats, page=page, has_next=len(books) == page_size,
            device_id=device_id, search=search, read_status=read_status,
            calibre_version=CalibreDBW.get_calibre_version())

@app.route('/feeds/<device_id>/books/<int:book_id>/file/<book_format>/')
def device_feed_download_book_file(device_id, book_id, book_format):
    device = app.database.get_device(device_id)
    if not device:
        return redirect(url_for("device_register"))
    return download_book_file(book_id, book_format)

@app.route('/feeds/<device_id>/books/<int:book_id>/cover')
def device_feed_get_cover(device_id, book_id):
    device = app.database.get_device(device_id)
    if not device:
        return redirect(url_for("device_register"))
    return get_cover(book_id)

@app.route('/feeds/<device_id>/books/<int:book_id>/thumb')
def device_feed_get_thumb(device_id, book_id):
    device = app.database.get_device(device_id)
    if not device:
        return redirect(url_for("device_register"))
    return get_thumb(book_id)

# List views
@app.route('/tasks')
def list_tasks():
    tasks = app.calibredb_wrap.list_tasks()
    return render_template('tasklist.html', tasklist=tasks,
            title='Tasks list', calibre_version=CalibreDBW.get_calibre_version())

@app.route('/settings')
def settings():
    return render_template('settings.html',
            title='Settings', calibre_version=CalibreDBW.get_calibre_version())

@app.route('/authors')
def list_authors():
    return render_template('list.html',
            title='Authors list', scope='authors', calibre_version=CalibreDBW.get_calibre_version())

@app.route('/tags')
def list_tags():
    return render_template('list.html',
            title='Tags list', scope='tags', calibre_version=CalibreDBW.get_calibre_version())

@app.route('/series')
def list_series():
    return render_template('list.html',
            title='Series list', scope='series', calibre_version=CalibreDBW.get_calibre_version())

# Books
@app.route('/books/<int:book_id>/edit', methods=['GET', 'POST'])
def book_edit(book_id):
    book, formats = app.calibredb_wrap.get_book_details(book_id)
    if not book:
        return redirect(url_for("index"))
    book['page_count'] = app.calibredb_wrap.ensure_page_count(book_id)
    book_formats = {'formats_sizes': formats,
            'formats_list': [i['format'] for i in formats]}
    return render_template('book_detail.html',
            book=book,
            formats=book_formats,
            formats_to=app.config['CALIBRE_EXT_CONV'],
            preferred=app.config['FORMAT_PREFERRED'],
            calibre_version=CalibreDBW.get_calibre_version())

@app.route('/books/<int:book_id>/metadata', methods=['POST'])
def book_refresh_metadata(book_id):
    return { 'success': app.calibredb_wrap.fetch_metadata(book_id, app.config['CALIBRE_TEMP_DIR'])}

@app.route('/books/<int:book_id>/save', methods=['POST'])
def book_save(book_id):
    if request.form.get('action') == 'bump':
        try:
            app.calibredb_wrap.bump_book(book_id)
            flash_success('Book bumped!')
        except (OSError, RuntimeError):
            flash_error('Error bumping book')
        return redirect(url_for('book_edit', book_id=book_id))

    metadata = {}
    book, formats = app.calibredb_wrap.get_book_details(book_id)
    for field in ['title', 'authors', 'publisher', 'comments',
            'languages', 'pubdate', 'series']:
        if field in request.form and \
                request.form.get(field) != str(book[field] or ''):
            metadata[field] = request.form.get(field)

    series = metadata.get('series', book['series'])
    if series and 'series_index' in request.form:
        series_index = parse_series_index(request.form.get('series_index'))
        if series_index != book['series_index'] or 'series' in metadata:
            metadata['series_index'] = series_index

    current_tags = {tag.strip() for tag in (book['tags'] or '').split(',') if tag.strip()}
    tags = {}
    for value in request.form.get('tags', book['tags'] or '').split(','):
        tag = value.strip()
        if tag and tag.lower() not in ('dnf', 'read'):
            tags[tag.lower()] = tag
    if request.form.get('dnf') == 'on':
        tags['dnf'] = 'DNF'
    elif request.form.get('read') == 'on':
        tags['read'] = 'read'
    if set(tags.values()) != current_tags:
        metadata['tags'] = ','.join(tags.values())

    if 'rating' in request.form:
        rating = request.form['rating']
        if rating != str(book['rating'] if book['rating'] is not None else 'Not rated'):
            metadata['rating'] = -1 if rating == 'Not rated' else int(rating) * 2
    if 'pubdate' in metadata:
        metadata['pubdate'] = '%s+00:00' % 'T'.join(metadata['pubdate'].split(' '))

    if len(metadata) == 0:
        flash_error('No changes saved')
    else:
        try:
            app.calibredb_wrap.save_metadata(book_id, metadata)
            flash_success('Metadata updated!')
        except Exception:
            flash_error('Error updating metadata')
    return redirect(url_for("book_edit", book_id=book_id))

@app.route('/books/<int:book_id>/formats/<book_format>/delete')
def delete_book_format(book_id, book_format):
    try:
        app.calibredb_wrap.remove_format(book_id, book_format)
        flash_success('%s deleted!' % book_format)
    except Exception:
        flash_error('Could not delete %s' % book_format)
    return redirect(url_for("book_edit", book_id=book_id))

@app.route('/books/<int:book_id>/delete')
def delete_book(book_id):
    try:
        app.calibredb_wrap.remove_book(book_id)
        flash_success('Book #%i deleted successfully!' % book_id)
    except Exception:
        flash_error('Could not delete book #%i' % book_id)
    return redirect(url_for("index"))

@app.route('/books/<int:book_id>/formats/add', methods=['POST'])
def add_format(book_id):
    if 'format_upload' in request.files:
        for format_file in request.files.getlist('format_upload'):
            ext = format_file.filename.split('.')
            if len(ext) <= 1 or ext[-1].upper() not in app.config['CALIBRE_EXT_UP']:
                flash_error('Could not add %s to library (Invalid file)' % format_file.filename)
                return redirect(url_for("index"))
            tmp_dir = app.config['CALIBRE_TEMP_DIR']
            tmp_file = os.path.join(tmp_dir,  secure_filename(format_file.filename))
            format_file.save(tmp_file)
            try:
                app.calibredb_wrap.add_format(book_id, tmp_file)
                flash_success('%s uploaded and added to library' % format_file.filename)
            except Exception:
                flash_error('Could not add %s to library' % format_file.filename)
            os.remove(tmp_file)
        return redirect(url_for("book_edit", book_id=book_id))
    else:
        flash_error('Please select a file to upload')
        return redirect(url_for("book_edit", book_id=book_id))

@app.route('/books/upload', methods=['POST'])
def upload():
    if 'books_upload' in request.files:
        for book_file in request.files.getlist('books_upload'):
            ext = book_file.filename.split('.')
            if len(ext) <= 1 or ext[-1].upper() not in app.config['CALIBRE_EXT_UP']:
                flash_error('Could not add %s to library (Invalid file)' % book_file.filename)
                return redirect(url_for("index"))
            tmp_dir = app.config['CALIBRE_TEMP_DIR']
            tmp_file = os.path.join(tmp_dir, secure_filename(book_file.filename))
            book_file.save(tmp_file)
            app.calibredb_wrap.add_book_async(tmp_file, book_file.filename, app.config.get('AUTOCONVERT', {}))
        flash_success('Upload queued — check Tasks for progress')
        return redirect(url_for("index"))
    else:
        flash_error('Please select a file to upload')
        return redirect(url_for("index"))

@app.route('/books/<int:book_id>/convert', methods=['POST'])
def convert_book(book_id):
    if 'format_from' in request.form and 'format_to' in request.form:
        app.calibredb_wrap.convert_book(book_id, request.form['format_from'], request.form['format_to'])
        flash_success('Conversion started for book id %i from %s to %s' % (book_id, request.form['format_from'], request.form['format_to']))
        return redirect(url_for("list_tasks"))
    return redirect(url_for('index'))

@app.route('/books/<int:book_id>/cover')
def get_cover(book_id):
    book = app.calibredb_wrap.get_book_cover_info(book_id)
    if book and book.has_cover:
        book_dir = os.path.join(app.config['CALIBRE_LIBRARY_PATH'], book.path)
        if os.path.exists(os.path.join(book_dir, 'cover.jpg')):
            return send_from_directory(book_dir, 'cover.jpg')
    return cover_placeholder_response(book_id,
                                      title=getattr(book, 'title', None) if book else None,
                                      authors=getattr(book, 'authors', None) if book else None)

THUMB_HEIGHT = 400

@app.route('/books/<int:book_id>/thumb')
def get_thumb(book_id):
    book = app.calibredb_wrap.get_book_cover_info(book_id)
    if not book or not book.has_cover:
        return cover_placeholder_response(book_id,
                                          title=getattr(book, 'title', None) if book else None,
                                          authors=getattr(book, 'authors', None) if book else None)

    book_dir = os.path.join(app.config['CALIBRE_LIBRARY_PATH'], book.path)
    thumb_path = os.path.join(book_dir, 'thumb.jpg')

    if not os.path.exists(thumb_path):
        cover_path = os.path.join(book_dir, 'cover.jpg')
        if not os.path.exists(cover_path):
            return cover_placeholder_response(book_id, title=book.title, authors=book.authors)
        try:
            img = Image.open(cover_path)
            ratio = THUMB_HEIGHT / img.height
            img = img.resize((int(img.width * ratio), THUMB_HEIGHT), Image.LANCZOS)
            img.save(thumb_path, 'JPEG', quality=80)
        except Exception:
            return send_from_directory(book_dir, 'cover.jpg')

    return send_from_directory(book_dir, 'thumb.jpg')

@app.route('/books/<int:book_id>/file/<book_format>/')
def download_book_file(book_id, book_format):
    book_format = book_format.upper()
    location = app.calibredb_wrap.get_book_file(book_id, book_format)
    if not location:
        abort(404)
    fpath, fname = location
    stem, sep, ext = fname.rpartition('.')
    if not sep:
        stem, ext = fname, ''

    info = app.calibredb_wrap.get_book_title_info(book_id) \
            if retitle_enabled() else None
    if not info or not info.series:
        return send_from_directory(fpath, fname, conditional=True,
                download_name=safe_download_name(stem, ext, fname),
                as_attachment=True)

    title = display_title(info.title, info.series, info.series_index)
    download_name = safe_download_name('%s - %s' % (title, info.authors)
            if info.authors else title, ext, fname)

    if book_format not in retitle_formats():
        return send_from_directory(fpath, fname, conditional=True,
                download_name=download_name, as_attachment=True)

    source = os.path.join(fpath, fname)
    tmp_dir = app.config['CALIBRE_TEMP_DIR']
    prune_retitled_temps(tmp_dir)
    tmp_file = os.path.join(tmp_dir, '%s%s_%i.%s' % (RETITLE_TEMP_PREFIX,
        book_id, uuid.uuid4().fields[1], ext.lower()))
    try:
        shutil.copyfile(source, tmp_file)
        app.calibredb_wrap.write_format_title(tmp_file, title)
    except Exception as e:
        print('could not retitle book %s (%s): %s' % (book_id, book_format, e),
                flush=True)
        if os.path.exists(tmp_file):
            os.remove(tmp_file)
        return send_from_directory(fpath, fname, conditional=True,
                download_name=download_name, as_attachment=True)

    # the rewrite is deterministic, so deriving validators from the source file
    # keeps them stable across requests and lets an interrupted download resume;
    # werkzeug would otherwise stat the throwaway copy and change them every time
    source_stat = os.stat(source)
    response = send_file(tmp_file, conditional=True, as_attachment=True,
            download_name=download_name,
            last_modified=source_stat.st_mtime,
            etag=retitled_etag(source_stat, title))
    # send_file sets direct_passthrough, which makes werkzeug skip the response
    # close callbacks entirely; unlinking the already-open file is the only
    # cleanup that survives an aborted download (POSIX keeps the fd valid)
    os.remove(tmp_file)
    return response


