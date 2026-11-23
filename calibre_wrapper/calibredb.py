import subprocess
import fcntl
import unicodedata
from sqlalchemy import create_engine, Table, MetaData, and_, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.sql import select, expression, or_, func
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.engine import Row
from threading import Thread, RLock
from tempfile import NamedTemporaryFile
import re
import os
import uuid
from . import logdb
from .page_count import extract_page_count

RE_ADDED_BOOK_ID = re.compile(r"^Added book ids: ([0-9]+)$")
RE_CALIBRE_VERSION = re.compile(r".*calibre ([0-9.]+).*")


def strip_accents(s):
    if s is None:
        return None
    return ''.join(c for c in unicodedata.normalize('NFKD', s)
                   if not unicodedata.combining(c))

def matches_tag(tags, tag):
    return or_(tags.collate('NOCASE') == tag, tags.like(f'{tag},%'),
               tags.like(f'%, {tag},%'), tags.like(f'%, {tag}'))

def reading_status(tags):
    names = {tag.strip().lower() for tag in (tags or '').split(',')}
    if 'dnf' in names:
        return 'dnf'
    if 'read' in names:
        return 'read'

class group_concat(expression.FunctionElement):
    name = "group_concat"
    inherit_cache = True


def threaded(fn):
    def wrapper(*args, **kwargs):
        thread = Thread(target=fn, args=args, kwargs=kwargs)
        thread.start()
        return thread
    return wrapper

@compiles(group_concat, 'sqlite')
def group_concat_sqlite(element, compiler, **kw):
    compiled = tuple(map(compiler.process, element.clauses))
    if len(compiled) == 2:
        return 'GROUP_CONCAT(%s, %s)' % compiled
    elif len(compiled) == 1:
        return 'GROUP_CONCAT(%s)' % compiled

class CalibreDBW:
    def _init_tables_metadata(self):
        meta = MetaData()
        self._tables = {
            'books': Table('Books', meta, autoload_with=self._db_ng),
            'authors': Table('authors', meta, autoload_with=self._db_ng),
            'comments': Table('comments', meta, autoload_with=self._db_ng),
            'identifiers': Table('identifiers', meta, autoload_with=self._db_ng),
            'books_series_link': Table('books_series_link', meta, autoload_with=self._db_ng),
            'books_publishers_link': Table('books_publishers_link', meta, autoload_with=self._db_ng),
            'books_tags_link': Table('books_tags_link', meta, autoload_with=self._db_ng),
            'books_authors_link': Table('books_authors_link', meta, autoload_with=self._db_ng),
            'books_languages_link': Table('books_languages_link', meta, autoload_with=self._db_ng),
            'books_ratings_link': Table('books_ratings_link', meta, autoload_with=self._db_ng),
            'series': Table('series', meta, autoload_with=self._db_ng),
            'Data': Table('Data', meta, autoload_with=self._db_ng),
            'tags': Table('tags', meta, autoload_with=self._db_ng),
            'publishers': Table('publishers', meta, autoload_with=self._db_ng),
            'languages': Table('languages', meta, autoload_with=self._db_ng),
            'ratings': Table('ratings', meta, autoload_with=self._db_ng),
        }

    def __init__(self, config):
        self._task_list_name = 'CALIBRE_WEBUI_TASKS_LIST'
        self._config = config
        self._calibre_lib_dir = self._config['CALIBRE_LIBRARY_PATH']
        self._calibre_db = os.path.join(self._calibre_lib_dir, 'metadata.db')
        self._db_ng = create_engine('sqlite:///%s' % self._calibre_db)

        @event.listens_for(self._db_ng, 'connect')
        def _register_udfs(dbapi_conn, _):
            dbapi_conn.create_function('unaccent', 1, strip_accents, deterministic=True)

        self._session = sessionmaker(self._db_ng)
        self._calibredb_lock = RLock()
        self._calibredb_lockfile = os.path.join(self._calibre_lib_dir, '.calibrewebui.lock')
        self._scan_pages_lock = RLock()
        self._scan_pages_running = False
        self._pages_column_id = None
        self._init_tables_metadata()
        self._ensure_pages_column()
        self.clear_tasks()

    def _ensure_pages_column(self):
        try:
            cc_table = Table('custom_columns', MetaData(), autoload_with=self._db_ng)
        except Exception as e:
            print('custom_columns table unavailable: %s' % e, flush=True)
            return
        with self._session() as session:
            stm = select(cc_table.c.id).where(cc_table.c.label == 'pages')
            row = session.execute(stm).first()
        if row is None:
            try:
                self._run_calibredb(['add_custom_column',
                    '--library-path', self._calibre_lib_dir,
                    'pages', 'Pages', 'int'])
            except Exception as e:
                print('failed to create #pages custom column: %s' % e, flush=True)
                return
            with self._session() as session:
                stm = select(cc_table.c.id).where(cc_table.c.label == 'pages')
                row = session.execute(stm).first()
        if row is None:
            return
        self._pages_column_id = row.id
        self._tables['pages_custom'] = Table(
            'custom_column_%d' % self._pages_column_id,
            MetaData(), autoload_with=self._db_ng)

    def _run_calibredb(self, args):
        return self._run_library_command(['calibredb'] + args)

    def _run_library_command(self, args):
        with self._calibredb_lock:
            with open(self._calibredb_lockfile, 'w') as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                res = subprocess.run(args, capture_output=True)
        if res.returncode != 0:
            err = 'error running cmd %s: %s' % (args, res.stderr.decode())
            print(err, flush=True)
            raise RuntimeError(err)
        return res

    def add_book(self, file_path):
        res = self._run_calibredb(['add', '-d', file_path,
            '--library-path', self._calibre_lib_dir])
        for line in res.stdout.decode().split('\n'):
            m = re.match(RE_ADDED_BOOK_ID, line)
            if m:
                return m.group(1)
        return -1

    def add_format(self, book_id, file_path):
        self._run_calibredb(['add_format',
            '--library-path', self._calibre_lib_dir, str(book_id),
            file_path])

    def remove_format(self, book_id, book_format):
        self._run_calibredb(['remove_format',
            '--library-path', self._calibre_lib_dir, str(book_id),
            book_format])
        if len(self.get_book_formats(book_id)) < 1:
            self.remove_book(book_id)

    def remove_book(self, book_id):
        self._run_calibredb(['remove', '--permanent',
            '--library-path', self._calibre_lib_dir, str(book_id)])

    def fetch_metadata(self, book_id, tmp_dir):
        book, formats = self.get_book_details(book_id)
        command = ['fetch-ebook-metadata', '-a', book['authors'], '-t', book['title'], '-o']
        tmp_file = NamedTemporaryFile(dir=tmp_dir)
        ret = subprocess.run(command, stdout=tmp_file)
        if ret.returncode != 0:
            return False
        try:
            self._run_calibredb(['set_metadata', str(book_id), tmp_file.name,
                '--library-path', self._calibre_lib_dir])
            self._run_calibredb(['embed_metadata', str(book_id)])
        except Exception:
            return False
        return True

    def save_metadata(self, book_id, metadata):
        command = ['set_metadata', '--library-path', self._calibre_lib_dir]
        for field, value in metadata.items():
            command.append('-f')
            command.append('%s:%s' % (field, value))
        command.append(str(book_id))
        self._run_calibredb(command)

    def bump_book(self, book_id):
        command = (
            'import sys\n'
            'from calibre.library import db\n'
            'from contextlib import closing\n'
            'with closing(db(sys.argv[1])) as library:\n'
            '    book_id = int(sys.argv[2])\n'
            '    if not library.new_api.has_id(book_id):\n'
            '        raise SystemExit("Book not found")\n'
            '    library.new_api.update_last_modified({book_id})'
        )
        self._run_library_command(['calibre-debug', '-c', command, '--',
                                   self._calibre_lib_dir, str(book_id)])

    def list_tasks(self):
        return logdb.JobLogsDB(self._config).list_joblogs()

    def clear_tasks(self):
        return logdb.JobLogsDB(self._config).clear_joblogs()

    def tasks_count(self):
        tasks = self.list_tasks()
        return {
            'CANCELED':
                sum(t['status'] == 'CANCELED' for t in tasks),
            'RUNNING':
                sum(t['status'] == 'RUNNING' for t in tasks),
            'COMPLETED':
                sum(t['status'] == 'COMPLETED' for t in tasks),
            }

    @threaded
    def add_book_async(self, file_path, filename, autoconvert_config):
        task_name = 'Upload book « %s »' % filename
        task_id = logdb.JobLogsDB(self._config).push_joblog(task_name, 'RUNNING')
        try:
            book_id = self.add_book(file_path)
            logdb.JobLogsDB(self._config).update_joblog(task_id, task_name, 'COMPLETED')
            ext = filename.rsplit('.', 1)[-1].upper()
            try:
                self.ensure_page_count(book_id, ext)
            except Exception as e:
                print('ensure_page_count failed for book %s: %s' % (book_id, e), flush=True)
            if ext in autoconvert_config:
                self.convert_book(book_id, ext, autoconvert_config[ext])
        except Exception:
            logdb.JobLogsDB(self._config).update_joblog(task_id, task_name, 'CANCELED')
        finally:
            if os.path.exists(file_path):
                os.remove(file_path)

    def ensure_page_count(self, book_id, fmt_hint=None, force=False):
        if not force:
            current = self.get_page_count(book_id)
            if current is not None:
                return current if current > 0 else None
        fmt = fmt_hint.upper() if fmt_hint else None
        if fmt not in ('PDF', 'EPUB'):
            fmt = self._pick_pageable_format(book_id)
        count = None
        if fmt:
            location = self.get_book_file(book_id, fmt)
            if location:
                fpath, fname = location
                count = extract_page_count(os.path.join(fpath, fname), fmt)
        self.set_page_count(book_id, count if count else 0)
        return count

    @threaded
    def scan_all_pages(self):
        with self._scan_pages_lock:
            if self._scan_pages_running:
                return
            self._scan_pages_running = True
        log = logdb.JobLogsDB(self._config)
        task_name = 'Scanning page counts'
        task_id = log.push_joblog(task_name, 'RUNNING')
        try:
            targets = sorted(self.list_all_book_ids())
            total = len(targets)
            done = 0
            written = 0
            for book_id in targets:
                try:
                    if self.ensure_page_count(book_id, force=True):
                        written += 1
                except Exception as e:
                    print('ensure_page_count failed for %s: %s' % (book_id, e), flush=True)
                done += 1
                if done % 10 == 0 or done == total:
                    log.update_joblog(task_id,
                        '%s: %d/%d' % (task_name, done, total), 'RUNNING')
            log.update_joblog(task_id,
                'Scanned page counts: wrote %d of %d' % (written, total), 'COMPLETED')
        except Exception as e:
            print('scan_all_pages failed: %s' % e, flush=True)
            log.update_joblog(task_id, '%s (failed)' % task_name, 'CANCELED')
        finally:
            with self._scan_pages_lock:
                self._scan_pages_running = False

    def _pick_pageable_format(self, book_id):
        formats = {f['format'].upper() for f in self.get_book_formats(book_id)}
        for candidate in ('PDF', 'EPUB'):
            if candidate in formats:
                return candidate
        return None

    @threaded
    def convert_book(self, book_id, format_from, format_to):
        task_name = 'Convert book « %s » from %s to %s' \
                    % (self.get_book_title(book_id), format_from, format_to)
        task_id = logdb.JobLogsDB(self._config).push_joblog(task_name, 'RUNNING')
        fpath, fname = self.get_book_file(book_id, format_from)
        tmp_dir = self._config['CALIBRE_TEMP_DIR']
        tmp_file = os.path.join(tmp_dir, 'calibre_temp_%s_%i.%s' % (book_id,
            uuid.uuid4().fields[1], format_to.lower()))
        fullpath = os.path.join(fpath, fname)
        try:
            subprocess.run(['ebook-convert', fullpath, tmp_file], check=True)
            if self.get_book(book_id) is None:
                self.add_book(tmp_file)
            else:
                self.add_format(book_id, tmp_file)
            os.remove(tmp_file)
            logdb.JobLogsDB(self._config).update_joblog(task_id, task_name, 'COMPLETED')
        except Exception:
            logdb.JobLogsDB(self._config).update_joblog(task_id, task_name, 'CANCELED')

    def search_books(self, search, attribute, page=1, limit=21, book_format=None, read_status=None):
        with self._session() as session:
            formats = select(func.group_concat(self._tables['Data'].c.format, ','))\
                .where(self._tables['Data'].c.book == self._tables['books'].c.id)\
                .correlate(self._tables['books'])\
                .scalar_subquery()\
                .label('formats')

            select_columns = [
                self._tables['books'].c.title,
                self._tables['books'].c.has_cover,
                self._tables['books'].c.id,
                formats
            ]

            author = select(group_concat(self._tables['authors'].c.name, ';'))\
                    .select_from(self._tables['authors'].join(self._tables['books_authors_link'],
                        self._tables['books_authors_link'].c.author == self._tables['authors'].c.id))\
                        .where(self._tables['books_authors_link'].c.book == self._tables['books'].c.id)\
                        .label('authors')
            select_columns.append(author)

            series = select(self._tables['series'].c.name)\
                    .select_from(self._tables['series'].join(self._tables['books_series_link'],
                        self._tables['books_series_link'].c.series == self._tables['series'].c.id))\
                    .where(self._tables['books_series_link'].c.book == self._tables['books'].c.id)\
                    .label('series')
            select_columns.append(series)
            select_columns.append(self._tables['books'].c.series_index)

            tags = select(group_concat(self._tables['tags'].c.name, ', '))\
                    .select_from(self._tables['tags'].join(self._tables['books_tags_link'],
                        self._tables['books_tags_link'].c.tag == self._tables['tags'].c.id))\
                    .where(self._tables['books_tags_link'].c.book == self._tables['books'].c.id)\
                    .label('tags')
            select_columns.append(tags)

            query = select(*select_columns)
            query = query.select_from(self._tables['books'].join(self._tables['Data'], self._tables['Data'].c.book == self._tables['books'].c.id))

            if book_format:
                format_conditions = [self._tables['Data'].c.format == f.upper()
                                for f in book_format.split(',')]
                query = query.where(or_(*format_conditions))

            group_by_columns = [self._tables['books'].c.id, self._tables['books'].c.title, self._tables['books'].c.has_cover, series, self._tables['books'].c.series_index, author]
            if not attribute or attribute == 'tags':
                group_by_columns.append(tags)

            query = query.group_by(*group_by_columns)

            if search:
                norm_search = strip_accents(search)
                if attribute and attribute in ['authors', 'series', 'tags']:
                    match attribute:
                        case 'authors':
                            query = query.where(func.unaccent(author).ilike(f'%{norm_search}%'))
                        case 'series':
                            query = query.where(func.unaccent(series).ilike(f'%{norm_search}%'))
                        case 'tags':
                            search_tags = search.split(',')
                            include_tags = [tag for tag in search_tags if not tag.startswith('-')]
                            exclude_tags = [tag[1:] for tag in search_tags if tag.startswith('-')]

                            conditions = []
                            if include_tags:
                                conditions.append(or_(*(matches_tag(tags, tag) for tag in include_tags)))
                            if exclude_tags:
                                excluded = or_(*(matches_tag(tags, tag) for tag in exclude_tags))
                                conditions.append(or_(tags.is_(None), ~excluded))

                            if conditions:
                                query = query.where(and_(*conditions))
                else:
                    query = query.where(
                        or_(
                            func.unaccent(self._tables['books'].c.title).ilike(f'%{norm_search}%'),
                            func.unaccent(author).ilike(f'%{norm_search}%')
                        )
                    )

            match read_status:
                case 'read':
                    query = query.where(and_(matches_tag(tags, 'read'), ~matches_tag(tags, 'dnf')))
                case 'dnf':
                    query = query.where(matches_tag(tags, 'dnf'))
                case 'unread':
                    query = query.where(or_(tags.is_(None),
                        ~or_(matches_tag(tags, 'read'), matches_tag(tags, 'dnf'))))

            if attribute == 'series':
                query = query.order_by(self._tables['books'].c.series_index)
            else:
                query = query.order_by(self._tables['books'].c.last_modified.desc())

            query = query.limit(limit).offset((page - 1) * limit)

            result = self.resultproxy_to_dict(session.execute(query).all())
            result = [dict(book, **{
                'read': reading_status(book['tags']) == 'read'
            }) for book in result]
            return result

    @staticmethod
    def resultproxy_to_dict(result):
        if not result:
            return {}
        if isinstance(result, Row):
            return {field: getattr(result, field) for field in result._fields}
        res = []
        for row in result:
            res.append(CalibreDBW.resultproxy_to_dict(row))
        return res

    _CALIBRE_VERSION = None
    @staticmethod
    def get_calibre_version():
        if CalibreDBW._CALIBRE_VERSION:
            return CalibreDBW._CALIBRE_VERSION
        res = subprocess.run(['calibre', '--version'], capture_output=True)
        m = re.match(RE_CALIBRE_VERSION, res.stdout.decode().replace("\n", ""))
        CalibreDBW._CALIBRE_VERSION = m.group(1)
        return CalibreDBW._CALIBRE_VERSION

    def list_books_attributes(self, attr_table, attr_link_column, limit=0, page=0):
        a_table = self._tables[attr_table]
        books_attr_link = self._tables['books_%s_link' % attr_table]
        link_col = getattr(books_attr_link.c, attr_link_column)

        with self._session() as session:
            stm = select(a_table.c.name, func.count(books_attr_link.c.id).label('book_count'))\
                .join(books_attr_link, link_col == a_table.c.id)\
                .group_by(a_table.c.id)\
                .order_by(a_table.c.name)

            if limit > 0 and page > 0:
                stm = stm.limit(limit).offset((page - 1) * limit)

            return [{'name': row.name, 'count': row.book_count}
                    for row in session.execute(stm).fetchall()]

    def list_tags(self, limit=0, page=0):
        return self.list_books_attributes('tags', 'tag', limit, page)

    def list_series(self, limit=0, page=0):
        return self.list_books_attributes('series', 'series', limit, page)

    def list_authors(self, limit=0, page=0):
        return self.list_books_attributes('authors', 'author', limit, page)

    def get_book_cover_info(self, book_id):
        with self._session() as session:
            authors = select(group_concat(self._tables['authors'].c.name, ';'))\
                    .select_from(self._tables['authors'].join(self._tables['books_authors_link'],
                        self._tables['books_authors_link'].c.author == self._tables['authors'].c.id))\
                    .where(self._tables['books_authors_link'].c.book == self._tables['books'].c.id)\
                    .label('authors')
            stm = select(self._tables['books'].c.has_cover,
                         self._tables['books'].c.path,
                         self._tables['books'].c.title,
                         authors)\
                    .where(self._tables['books'].c.id == book_id)
            return session.execute(stm).first()

    def get_book(self, book_id):
        with self._session() as session:
            author = select(group_concat(self._tables['authors'].c.name, ';'))\
                    .select_from(self._tables['authors'].join(self._tables['books_authors_link'],
                        self._tables['books_authors_link'].c.author == self._tables['authors'].c.id))\
                    .where(self._tables['books_authors_link'].c.book == self._tables['books'].c.id)\
                    .label('authors')
            series = select(self._tables['series'].c.name)\
                    .select_from(self._tables['series'].join(self._tables['books_series_link'],
                        self._tables['books_series_link'].c.series == self._tables['series'].c.id))\
                    .where(self._tables['books_series_link'].c.book == self._tables['books'].c.id)\
                    .label('series')
            comment = select(self._tables['comments'].c.text)\
                    .where(self._tables['comments'].c.book == book_id).label('comments')
            isbn = select(self._tables['identifiers'].c.val)\
                    .where(and_(self._tables['identifiers'].c.book == book_id,
                        self._tables['identifiers'].c.type == 'isbn')).label('isbn')
            tags = select(group_concat(self._tables['tags'].c.name, ', '))\
                    .select_from(self._tables['tags'].join(self._tables['books_tags_link'],
                        self._tables['books_tags_link'].c.tag == self._tables['tags'].c.id))\
                    .where(self._tables['books_tags_link'].c.book == self._tables['books'].c.id)\
                    .label('tags')
            publisher = select(group_concat(self._tables['publishers'].c.name, ', '))\
                    .select_from(self._tables['publishers'].join(self._tables['books_publishers_link'],
                        self._tables['books_publishers_link'].c.publisher == self._tables['publishers'].c.id))\
                    .where(self._tables['books_publishers_link'].c.book == self._tables['books'].c.id)\
                    .label('publisher')
            languages = select(group_concat(self._tables['languages'].c.lang_code, ', '))\
                    .select_from(self._tables['languages'].join(self._tables['books_languages_link'],
                        self._tables['books_languages_link'].c.lang_code == self._tables['languages'].c.id))\
                    .where(self._tables['books_languages_link'].c.book == self._tables['books'].c.id)\
                    .label('languages')
            rating = select(self._tables['ratings'].c.rating)\
                    .select_from(self._tables['ratings'].join(self._tables['books_ratings_link'],
                        self._tables['books_ratings_link'].c.rating == self._tables['ratings'].c.id))\
                    .where(self._tables['books_ratings_link'].c.book == self._tables['books'].c.id)\
                    .label('rating')

            stm = select(self._tables['books'].c.title, self._tables['books'].c.path, self._tables['books'].c.pubdate,
                        self._tables['books'].c.has_cover, self._tables['books'].c.id, self._tables['books'].c.series_index,
                        author, comment, isbn, series, tags, publisher, languages, rating)\
                    .where(self._tables['books'].c.id == book_id)
            return session.execute(stm).first()

    def get_book_attributes(self, book_id, attribute_table_name,
                            attribute_column_name,
                            attribute_link_name,
                            first=False):
        with self._session() as session:
            books_attributes_link = self._tables['books_%s_link'
                    % attribute_table_name]
            attributes = self._tables[attribute_table_name]

            stm = select(getattr(attributes.c, attribute_column_name))\
                    .select_from( attributes.join(books_attributes_link,
                        getattr(books_attributes_link.c,
                            attribute_link_name) == attributes.c.id))\
                        .where(books_attributes_link.c.book == book_id)
            res = session.execute(stm)

            if res is None:
                return {} if first else []
            if first:
                return self.resultproxy_to_dict(res.first())

            return self.resultproxy_to_dict(res.all())

    def get_book_tags(self, book_id):
        return self.get_book_attributes(book_id, 'tags', 'name', 'tag')

    def get_book_publishers(self, book_id):
        return self.get_book_attributes(book_id, 'publishers', 'name',
                'publisher')

    def get_book_ratings(self, book_id):
        return self.get_book_attributes(book_id, 'ratings', 'rating', 'rating',
                first=True)

    def get_book_languages(self, book_id):
        return self.get_book_attributes(book_id, 'languages', 'lang_code',
                'lang_code')

    def get_book_details(self, book_id):
        book, formats = self.resultproxy_to_dict(self.get_book(book_id)), None
        if book:
            book['authors'] = ' & '.join(book['authors'].split(';')) if book['authors'] else ''
            book['series'] = ' & '.join(book['series'].split(';')) if book['series'] else ''
            # calibredb refuses to set series_index on a book without a series,
            # so a leftover index must not be shown or compared against
            if not book['series']:
                book['series_index'] = 1.0
            book['rating'] = int(book['rating'] / 2) if book['rating'] else book['rating']
            status = reading_status(book['tags'])
            book['read'] = status == 'read'
            book['dnf'] = status == 'dnf'
            formats = self.get_book_formats(book_id)
        return (book, formats)

    def get_book_formats(self, book_id):
        formats = []
        with self._session() as session:
            stm = select(self._tables['Data']).where(self._tables['Data'].c.book == book_id)
            for book_format in session.execute(stm).fetchall():
                formats.append({'format': book_format.format,
                    'size': '%.2f' % (
                        book_format.uncompressed_size / (1024*1024))})
            return formats

    def get_book_title(self, book_id):
        with self._session() as session:
            stm = select(self._tables['books'].c.title).where(self._tables['books'].c.id == book_id)
            return session.execute(stm).first().title

    def get_book_title_info(self, book_id):
        with self._session() as session:
            authors = select(group_concat(self._tables['authors'].c.name, ' & '))\
                    .select_from(self._tables['authors'].join(self._tables['books_authors_link'],
                        self._tables['books_authors_link'].c.author == self._tables['authors'].c.id))\
                    .where(self._tables['books_authors_link'].c.book == self._tables['books'].c.id)\
                    .label('authors')
            series = select(self._tables['series'].c.name)\
                    .select_from(self._tables['series'].join(self._tables['books_series_link'],
                        self._tables['books_series_link'].c.series == self._tables['series'].c.id))\
                    .where(self._tables['books_series_link'].c.book == self._tables['books'].c.id)\
                    .label('series')
            stm = select(self._tables['books'].c.title,
                         self._tables['books'].c.series_index,
                         series, authors)\
                    .where(self._tables['books'].c.id == book_id)
            return session.execute(stm).first()

    def write_format_title(self, file_path, title):
        res = subprocess.run(['ebook-meta', file_path, '--title', title],
                capture_output=True)
        if res.returncode != 0:
            err = 'error retitling %s: %s' % (file_path, res.stderr.decode())
            print(err, flush=True)
            raise RuntimeError(err)

    def get_book_file(self, book_id, book_format):
        with self._session() as session:
            stm = select(self._tables['Data'].c.name, self._tables['books'].c.path)\
                    .join(self._tables['books'], self._tables['books'].c.id == self._tables['Data'].c.book)\
                    .where(self._tables['Data'].c.book == book_id)\
                    .where(self._tables['Data'].c.format == book_format)
            row = session.execute(stm).first()
            if row:
                return os.path.join(self._calibre_lib_dir, row.path), '%s.%s' % (row.name, book_format.lower())

    def list_all_book_ids(self):
        with self._session() as session:
            stm = select(self._tables['books'].c.id)
            return [row.id for row in session.execute(stm).fetchall()]

    def get_page_count(self, book_id):
        if not self._pages_column_id or 'pages_custom' not in self._tables:
            return None
        with self._session() as session:
            t = self._tables['pages_custom']
            stm = select(t.c.value).where(t.c.book == book_id)
            row = session.execute(stm).first()
            return row.value if row else None

    def set_page_count(self, book_id, count):
        if not self._pages_column_id:
            return
        self._run_calibredb(['set_custom',
            '--library-path', self._calibre_lib_dir,
            'pages', str(book_id), str(int(count))])
