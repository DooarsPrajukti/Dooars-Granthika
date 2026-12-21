"""
books/views.py
Dooars Granthika — Books module views.
"""

import io
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import BookForm
from .models import Book, BookCopy, Category
from .services import create_book_copies

# ── How many available copies counts as "low stock"
LOW_STOCK_THRESHOLD = 3


# ─────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────

def _library_admin_required(fn):
    """Ensure the logged-in user owns a Library (blocks portal members and non-library accounts)."""
    from functools import wraps

    @wraps(fn)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if hasattr(request.user, "member_profile"):
            from portal.services import get_portal_home_url_name
            return redirect(get_portal_home_url_name(request.user.member_profile.role))
        if not hasattr(request.user, "library"):
            if request.user.is_superuser or hasattr(request.user, "staff_profile"):
                return redirect("superuser:dashboard")
            messages.error(request, "A library account is required to access book management.")
            return redirect("accounts:signin")
        return fn(request, *args, **kwargs)
    return _wrapped


def _user_books(user):
    return Book.objects.select_related("category").filter(owner=user)


def _user_categories(user):
    return Category.objects.filter(owner=user)


def _filter_books(qs, request):
    q        = request.GET.get("q", "").strip()
    category = request.GET.get("category", "").strip()
    stock    = request.GET.get("stock", "").strip()

    if q:
        qs = qs.filter(
            Q(title__icontains=q)    |
            Q(author__icontains=q)   |
            Q(isbn__icontains=q)     |
            Q(publisher__icontains=q)
        )
    if category:
        qs = qs.filter(category__slug=category)

    if stock in ("available", "low-stock", "out-stock"):
        qs = qs.annotate(
            _avail=Count(
                "copies",
                filter=Q(copies__status=BookCopy.Status.AVAILABLE),
            )
        )
        if stock == "available":
            qs = qs.filter(_avail__gt=LOW_STOCK_THRESHOLD)
        elif stock == "low-stock":
            qs = qs.filter(_avail__gt=0, _avail__lte=LOW_STOCK_THRESHOLD)
        elif stock == "out-stock":
            qs = qs.filter(_avail=0)

    return qs


def _get_library_code(user) -> str:
    """
    Return the 3-character library code for the given user.
    Reads accounts_library.library_name — first 3 characters, uppercased.

    e.g.  library_name = "Dooars Granthika"  →  "DOO"
    """
    from .services import derive_library_code
    try:
        library = getattr(user, "library", None)
        if library is None:
            from accounts.models import Library
            library = Library.objects.get(user=user)
        return derive_library_code(library)
    except Exception as exc:
        raise ValueError(
            f"Could not derive library code from library_name: {exc}. "
            "Ensure accounts_library.library_name is set in Settings."
        )


def _find_title_author_edition_duplicate(user, title, author, edition):
    return Book.objects.filter(
        owner=user,
        title__iexact=title,
        author__iexact=author,
        edition__iexact=edition,
    ).first()


# ─────────────────────────────────────────────────────────────
# Book List
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def book_list(request):
    qs = _user_books(request.user).prefetch_related("copies")
    qs = _filter_books(qs, request)

    paginator = Paginator(qs, 20)
    page_obj  = paginator.get_page(request.GET.get("page"))

    return render(request, "books/book_list.html", {
        "books":      page_obj,
        "page_obj":   page_obj,
        "paginator":  paginator,
        "categories": _user_categories(request.user),
    })


# ─────────────────────────────────────────────────────────────
# Book Detail
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def book_detail(request, pk):
    book = get_object_or_404(
        _user_books(request.user).prefetch_related("copies"),
        pk=pk,
    )
    return render(request, "books/book_detail.html", {"book": book})


# ─────────────────────────────────────────────────────────────
# Book Create
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def book_create(request):
    from .forms import ExcelImportForm, parse_excel_rows

    form_type = request.POST.get("form_type", "manual") if request.method == "POST" else "manual"

    if request.method == "POST" and form_type == "import_upload":
        import_form = ExcelImportForm(request.POST, request.FILES)
        if import_form.is_valid():
            results = parse_excel_rows(import_form.cleaned_data["excel_file"], request.user)
            if not results:
                messages.error(request, "The file appears to be empty.")
            else:
                session_rows = []
                for r in results:
                    d = dict(r["data"])
                    cat = d.get("category")
                    d["category_pk"]       = cat.pk   if cat else None
                    d["category_name"]     = cat.name if cat else ""
                    d["category_created"]  = d.get("_category_created", False)
                    d.pop("_category_created", None)
                    d.pop("category", None)
                    # Decimal is not JSON-serialisable — store as string
                    if d.get("price") is not None:
                        d["price"] = str(d["price"])
                    session_rows.append({
                        "row":    r["row"],
                        "data":   d,
                        "status": r["status"],
                        "errors": r["errors"],
                        "book_pk": r["book"].pk if r["book"] else None,
                    })
                request.session["import_preview"] = session_rows
                new_c = sum(1 for r in results if r["status"] == "new")
                dup_c = sum(1 for r in results if r["status"] == "duplicate")
                err_c = sum(1 for r in results if r["status"] == "error")
                return render(request, "books/book_form.html", {
                    "form":             BookForm(user=request.user),
                    "categories":       _user_categories(request.user),
                    "import_form":      import_form,
                    "import_step":      "preview",
                    "import_rows":      session_rows,
                    "import_new_count": new_c,
                    "import_dup_count": dup_c,
                    "import_err_count": err_c,
                })
        return render(request, "books/book_form.html", {
            "form":        BookForm(user=request.user),
            "categories":  _user_categories(request.user),
            "import_form": import_form,
            "import_step": None,
        })

    if request.method == "POST" and form_type == "import_confirm":
        session_rows  = request.session.pop("import_preview", [])
        if not session_rows:
            messages.error(request, "Import session expired. Please upload the Excel file again.")
            return redirect("books:book_create")
        selected_rows = set(request.POST.getlist("selected_rows"))
        created = updated = skipped = 0
        lib_code = _get_library_code(request.user)
        library = getattr(request.user, "library", None)
        from subscriptions.features import check_library_quota

        for r in session_rows:
            if str(r["row"]) not in selected_rows or r["status"] == "error":
                skipped += 1
                continue
            d   = r["data"]
            cat = Category.objects.filter(pk=d.get("category_pk"), owner=request.user).first() if d.get("category_pk") else None
            total = max(int(d.get("total_copies") or 1), 1)

            title   = d.get("title", "")
            author  = d.get("author", "")
            edition = d.get("edition", "")

            existing = (
                Book.objects.filter(owner=request.user, isbn=d["isbn"]).first()
                or _find_title_author_edition_duplicate(request.user, title, author, edition)
            )
            ok_copies, err_copies = check_library_quota(library, "book_copies", total)
            if not ok_copies:
                messages.warning(request, err_copies)
                break
            if existing:
                with transaction.atomic():
                    create_book_copies(existing, lib_code, total)
                updated += 1
                continue
            ok_books, err_books = check_library_quota(library, "books", 1)
            if not ok_books:
                messages.warning(request, err_books)
                break

            with transaction.atomic():
                book = Book.objects.create(
                    owner            = request.user,
                    isbn             = d["isbn"],
                    title            = title,
                    author           = author,
                    category         = cat,
                    publisher        = d.get("publisher", ""),
                    publication_year = d.get("publication_year") or None,
                    language         = d.get("language", ""),
                    edition          = edition,
                    shelf_location   = d.get("shelf_location", ""),
                    description      = d.get("description", ""),
                    price            = d.get("price"),
                    total_copies     = total,
                    available_copies = total,
                )
                create_book_copies(book, lib_code, total)
            created += 1

        parts = []
        if created: parts.append(f"{created} book{'s' if created != 1 else ''} imported")
        if updated: parts.append(f"{updated} updated")
        if skipped: parts.append(f"{skipped} skipped")
        messages.success(request, (" · ".join(parts) + ".") if parts else "No rows imported.")
        return redirect("books:book_list")

    if request.method == "POST" and form_type == "manual":
        form = BookForm(request.POST, request.FILES, user=request.user)
        if form.is_valid():
            lib_code = _get_library_code(request.user)
            total    = form.cleaned_data.get("total_copies", 1)
            library  = getattr(request.user, "library", None)
            from subscriptions.features import check_library_quota
            ok_books, err_books = check_library_quota(library, "books", 1)
            if not ok_books:
                messages.warning(request, err_books)
                return redirect("subscriptions:plans")
            ok_copies, err_copies = check_library_quota(library, "book_copies", total)
            if not ok_copies:
                messages.warning(request, err_copies)
                return redirect("subscriptions:plans")

            with transaction.atomic():
                book                  = form.save(commit=False)
                book.owner        = request.user
                book.category     = form.cleaned_data["category"]
                book.total_copies     = total
                book.available_copies = total
                price_raw             = form.cleaned_data.get("price")
                book.price            = price_raw if price_raw is not None else None
                img = form.cleaned_data.get("cover_image")
                if img:
                    book.cover_image     = img["data"]
                    book.cover_mime_type = img["mime"]
                book.save()
                create_book_copies(book, lib_code, total)

            if hasattr(form, "_created_category"):
                messages.info(request, f'New category "{form._created_category}" was created.')
            elif hasattr(form, "_reused_category"):
                messages.info(request, f'Existing category "{form._reused_category}" was reused.')
            messages.success(
                request,
                f'"{book.title}" added with {total} physical '
                f'{"copy" if total == 1 else "copies"}.',
            )
            return redirect("books:book_detail", pk=book.pk)
    else:
        form = BookForm(user=request.user)

    return render(request, "books/book_form.html", {
        "form":        form,
        "categories":  _user_categories(request.user),
        "import_form": __import__("books.forms", fromlist=["ExcelImportForm"]).ExcelImportForm(),
        "import_step": None,
    })


# ─────────────────────────────────────────────────────────────
# Book Update
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def book_update(request, pk):
    book = get_object_or_404(Book, pk=pk, owner=request.user)

    if request.method == "POST":
        form = BookForm(request.POST, request.FILES, instance=book, user=request.user)
        if form.is_valid():
            try:
                lib_code = _get_library_code(request.user)
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect("books:book_detail", pk=book.pk)
            new_total     = form.cleaned_data.get("total_copies", book.copy_count)
            current_total = book.copy_count
            if new_total > current_total:
                extra = new_total - current_total
                library = getattr(request.user, "library", None)
                from subscriptions.features import check_library_quota
                ok_copies, err_copies = check_library_quota(library, "book_copies", extra)
                if not ok_copies:
                    messages.warning(request, err_copies)
                    return redirect("subscriptions:plans")

            with transaction.atomic():
                updated          = form.save(commit=False)
                updated.category = form.cleaned_data["category"]
                price_raw        = form.cleaned_data.get("price")
                updated.price    = price_raw if price_raw is not None else None
                img = form.cleaned_data.get("cover_image")
                cover_changed = False
                if img is False:
                    updated.cover_image     = None
                    updated.cover_mime_type = ""
                    cover_changed = True
                elif img:
                    updated.cover_image     = img["data"]
                    updated.cover_mime_type = img["mime"]
                    cover_changed = True
                else:
                    updated.cover_image     = book.cover_image
                    updated.cover_mime_type = book.cover_mime_type
                updated.save()

                update_kwargs = {
                    "total_copies": current_total,
                }
                if cover_changed:
                    update_kwargs["cover_image"]     = updated.cover_image
                    update_kwargs["cover_mime_type"] = updated.cover_mime_type
                Book.objects.filter(pk=book.pk).update(**update_kwargs)

                if new_total > current_total:
                    extra = new_total - current_total
                    create_book_copies(book, lib_code, extra)
                    messages.info(request, f"{extra} new physical {'copy' if extra == 1 else 'copies'} generated.")
                elif new_total < current_total:
                    messages.warning(
                        request,
                        f"Existing copy count ({current_total}) cannot be reduced from this form; metadata was updated.",
                    )

            if hasattr(form, "_created_category"):
                messages.info(request, f'New category "{form._created_category}" was created.')
            elif hasattr(form, "_reused_category"):
                messages.info(request, f'Existing category "{form._reused_category}" was reused.')
            messages.success(request, f'"{book.title}" was updated successfully.')
            return redirect("books:book_detail", pk=book.pk)
    else:
        form = BookForm(instance=book, user=request.user,
                        initial={"total_copies": book.copy_count})

    return render(request, "books/book_form.html", {
        "form":       form,
        "categories": _user_categories(request.user),
    })


# ─────────────────────────────────────────────────────────────
# Book Delete
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def book_delete(request, pk):
    book = get_object_or_404(Book, pk=pk, owner=request.user)
    if request.method == "POST":
        title = book.title
        book.delete()
        messages.success(request, f"{title} was deleted.")
        return redirect("books:book_list")
    return render(request, "books/book_delete.html", {"book": book})


# ─────────────────────────────────────────────────────────────
# Borrow / Return a Copy
# ─────────────────────────────────────────────────────────────

@_library_admin_required
@require_POST
def borrow_copy(request):
    messages.warning(
        request,
        "Please issue books through the Transactions module so member loans, due dates, and fines stay in sync.",
    )
    return redirect("transactions:issue_book")


@_library_admin_required
@require_POST
def return_copy(request):
    messages.warning(
        request,
        "Please return books through the Transactions module so loans, fines, and pre-bookings stay in sync.",
    )
    return redirect("transactions:transaction_list")


# ─────────────────────────────────────────────────────────────
# Stock Dashboard
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def stock_dashboard(request):
    all_books  = _user_books(request.user).prefetch_related("copies")
    total_books = all_books.count()

    low_stock_count    = 0
    out_of_stock_count = 0
    available_books    = 0
    for book in all_books:
        avail = book.available_copy_count
        if avail == 0:
            out_of_stock_count += 1
        elif avail <= LOW_STOCK_THRESHOLD:
            low_stock_count += 1
            available_books += 1
        else:
            available_books += 1

    def pct(n):
        return round(n / total_books * 100) if total_books else 0

    # Progress bar segments must be mutually exclusive and sum to 100.
    # above_threshold = books with > LOW_STOCK_THRESHOLD available copies
    above_threshold = total_books - low_stock_count - out_of_stock_count
    _low_pct  = pct(low_stock_count)
    _out_pct  = pct(out_of_stock_count)
    _above_pct = (100 - _low_pct - _out_pct) if total_books else 0

    category_stats = []
    for cat in _user_categories(request.user):
        cat_qs    = all_books.filter(category=cat)
        total     = cat_qs.count()
        available = sum(1 for b in cat_qs if b.available_copy_count > 0)
        category_stats.append({
            "name":      cat.name,
            "total":     total,
            "available": available,
            "pct":       round(available / total * 100) if total else 0,
        })

    most_issued_qs = sorted(all_books, key=lambda b: b.borrowed_copy_count, reverse=True)[:5]
    most_issued    = []
    for b in most_issued_qs:
        b.issue_count = b.borrowed_copy_count
        most_issued.append(b)

    recent_books   = all_books.order_by("-created_at")[:5]
    low_stock_list = [b for b in all_books if 0 < b.available_copy_count <= LOW_STOCK_THRESHOLD]

    return render(request, "books/book_stock_dashboard.html", {
        "total_books":        total_books,
        "available_books":    available_books,
        "low_stock_count":    low_stock_count,
        "out_of_stock_count": out_of_stock_count,
        # Stat-card percentages (available includes low-stock books too)
        "available_pct":      pct(available_books),
        "low_pct":            _low_pct,
        "out_pct":            _out_pct,
        # Progress-bar percentages — three exclusive segments summing to 100
        "bar_above_pct":      _above_pct,
        "bar_low_pct":        _low_pct,
        "bar_out_pct":        _out_pct,
        "category_stats":     category_stats,
        "most_issued":        most_issued,
        "recent_books":       recent_books,
        "low_stock_list":     low_stock_list,
        "low_threshold":      LOW_STOCK_THRESHOLD,
    })


# ─────────────────────────────────────────────────────────────
# Export
# ─────────────────────────────────────────────────────────────

@login_required
def export_books(request):
    qs = _user_books(request.user).prefetch_related("copies")
    qs = _filter_books(qs, request)

    all_books     = list(qs)
    total_count   = len(all_books)
    preview_limit = 8
    preview_books = all_books[:preview_limit]
    preview_more  = max(0, total_count - preview_limit)

    total_sum     = sum(b.copy_count           for b in all_books)
    available_sum = sum(b.available_copy_count for b in all_books)
    issued_sum    = total_sum - available_sum

    return render(request, "books/book_export.html", {
        "preview_books":        preview_books,
        "preview_more":         preview_more,
        "total_count":          total_count,
        "total_copies_sum":     total_sum,
        "available_copies_sum": available_sum,
        "issued_copies_sum":    issued_sum,
        "categories":           _user_categories(request.user),
    })


@_library_admin_required
def export_books_excel(request):
    from core.security import safe_spreadsheet_cell
    from subscriptions.features import library_has_feature

    library = getattr(request.user, "library", None)
    if not library_has_feature(library, "export"):
        messages.warning(request, "Excel Export is not included in your current subscription plan.")
        return redirect("subscriptions:plans")

    try:
        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except ImportError:
        messages.error(request, "openpyxl is not installed. Run: pip install openpyxl")
        return redirect("books:export_books")

    qs = _user_books(request.user).prefetch_related("copies")
    qs = _filter_books(qs, request)
    books = list(qs)  # evaluate once — prefetch cache used for all copy lookups

    HEADER_FILL  = PatternFill("solid", fgColor="0A1628")
    HEADER_FONT  = Font(color="FFFFFF", bold=True, size=9)
    TOTALS_FILL  = PatternFill("solid", fgColor="1E3A5F")
    TOTALS_FONT  = Font(color="FFFFFF", bold=True, size=9)
    GREEN_FILL   = PatternFill("solid", fgColor="DCFCE7")
    ORANGE_FILL  = PatternFill("solid", fgColor="FFF7ED")
    RED_FILL     = PatternFill("solid", fgColor="FEE2E2")
    CENTER       = Alignment(horizontal="center", vertical="center")
    THIN         = Side(style="thin", color="D1D5DB")
    BORDER       = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Book Catalogue"

    headers    = ["#","Title","Author","ISBN","Category","Publisher","Language","Edition","Total Copies","Available","Borrowed","Price (₹)","Shelf Location","Added On"]
    col_widths = [4, 32, 22, 18, 16, 20, 11, 12, 12, 10, 10, 11, 14, 12]

    ws.append(headers)
    ws.row_dimensions[1].height = 22
    for ci, (_, w) in enumerate(zip(headers, col_widths), 1):
        cell = ws.cell(row=1, column=ci)
        cell.fill = HEADER_FILL; cell.font = HEADER_FONT
        cell.alignment = CENTER; cell.border = BORDER
        ws.column_dimensions[get_column_letter(ci)].width = w
    ws.freeze_panes = "A2"

    for idx, book in enumerate(books, 1):
        avail    = book.available_copy_count
        borrowed = book.borrowed_copy_count
        total    = book.copy_count
        price    = float(book.price) if book.price is not None else ""
        ws.append([idx, safe_spreadsheet_cell(book.title), safe_spreadsheet_cell(book.author), safe_spreadsheet_cell(book.isbn),
            safe_spreadsheet_cell(book.category.name if book.category else ""),
            safe_spreadsheet_cell(book.publisher), safe_spreadsheet_cell(book.language), safe_spreadsheet_cell(book.edition),
            total, avail, borrowed, price,
            safe_spreadsheet_cell(book.shelf_location), book.created_at.strftime("%d/%m/%Y")])
        r = ws.max_row
        avail_cell = ws.cell(row=r, column=10)
        if avail == 0:                          avail_cell.fill = RED_FILL
        elif avail <= LOW_STOCK_THRESHOLD:      avail_cell.fill = ORANGE_FILL
        else:                                   avail_cell.fill = GREEN_FILL
        for ci in range(1, len(headers) + 1):
            ws.cell(row=r, column=ci).border = BORDER

    last_data = ws.max_row
    if last_data >= 2:
        ws.append(["", "TOTALS", "", "", "", "", "", "",
            f"=SUM(I2:I{last_data})", f"=SUM(J2:J{last_data})",
            f"=SUM(K2:K{last_data})", "", "", ""])
    else:
        ws.append(["", "TOTALS", "", "", "", "", "", "", 0, 0, 0, "", "", ""])
    for ci in range(1, len(headers) + 1):
        cell = ws.cell(row=ws.max_row, column=ci)
        cell.fill = TOTALS_FILL; cell.font = TOTALS_FONT
        cell.alignment = CENTER; cell.border = BORDER
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{last_data}"

    ws2 = wb.create_sheet("Physical Copies")
    s2_headers = ["Copy ID","Book Title","Author","ISBN","Status","Borrowed At","Returned At","Created"]
    ws2.append(s2_headers)
    ws2.row_dimensions[1].height = 22
    col_widths2 = [18, 32, 22, 18, 12, 18, 18, 14]
    for ci, w in enumerate(col_widths2, 1):
        cell = ws2.cell(row=1, column=ci)
        cell.fill = HEADER_FILL; cell.font = HEADER_FONT
        cell.alignment = CENTER; cell.border = BORDER
        ws2.column_dimensions[get_column_letter(ci)].width = w
    ws2.freeze_panes = "A2"

    for book in books:  # reuse the same list — no second DB hit
        for copy in book.copies.all():
            ws2.append([safe_spreadsheet_cell(copy.copy_id), safe_spreadsheet_cell(book.title), safe_spreadsheet_cell(book.author), safe_spreadsheet_cell(book.isbn),
                safe_spreadsheet_cell(copy.get_status_display()),
                copy.borrowed_at.strftime("%d/%m/%Y %H:%M") if copy.borrowed_at else "",
                copy.returned_at.strftime("%d/%m/%Y %H:%M") if copy.returned_at else "",
                copy.created_at.strftime("%d/%m/%Y")])
            for ci in range(1, len(s2_headers) + 1):
                ws2.cell(row=ws2.max_row, column=ci).border = BORDER

    buf = io.BytesIO()
    wb.save(buf); buf.seek(0)
    filename = f"dooars_granthika_books_{date.today():%Y%m%d}.xlsx"
    resp = HttpResponse(buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


# ─────────────────────────────────────────────────────────────
# Update Stock / Cover / Import / Template
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def update_stock(request):
    return render(request, "books/book_stock_update.html", {
        "categories": _user_categories(request.user),
    })


@_library_admin_required
def book_cover(request, pk):
    from django.http import Http404
    book = get_object_or_404(Book, pk=pk, owner=request.user)
    raw = book.cover_image
    if raw is None:
        raise Http404("No cover image.")
    image_bytes = bytes(raw)
    if not image_bytes:
        raise Http404("Cover image is empty.")

    # ETag from updated_at — changes whenever the book record is saved
    etag = f'"{pk}-{int(book.updated_at.timestamp())}"'
    if request.META.get("HTTP_IF_NONE_MATCH") == etag:
        return HttpResponse(status=304)

    mime = (book.cover_mime_type or "image/jpeg").strip() or "image/jpeg"
    response = HttpResponse(image_bytes, content_type=mime)
    response["ETag"] = etag
    response["Cache-Control"] = "private, max-age=0, must-revalidate"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@_library_admin_required
def import_books_excel(request):
    from .forms import ExcelImportForm, parse_excel_rows

    step = request.POST.get("step", "upload")

    if request.method == "POST" and step == "upload":
        form = ExcelImportForm(request.POST, request.FILES)
        if form.is_valid():
            results = parse_excel_rows(form.cleaned_data["excel_file"], request.user)
            if not results:
                messages.error(request, "The file appears to be empty.")
                return render(request, "books/book_import.html", {"form": form, "step": "upload"})

            session_rows = []
            for r in results:
                d   = dict(r["data"])
                cat = d.get("category")
                d["category_pk"]   = cat.pk   if cat else None
                d["category_name"] = cat.name if cat else ""
                d.pop("category", None)
                d.pop("_category_created", None)
                # Decimal is not JSON-serialisable — store as string
                if d.get("price") is not None:
                    d["price"] = str(d["price"])
                session_rows.append({
                    "row": r["row"], "data": d, "status": r["status"],
                    "errors": r["errors"],
                    "book_pk":    r["book"].pk  if r["book"] else None,
                    "book_title": str(r["book"]) if r["book"] else "",
                })
            request.session["import_preview"] = session_rows
            return render(request, "books/book_import.html", {
                "step":      "preview",
                "rows":      session_rows,
                "new_count": sum(1 for r in results if r["status"] == "new"),
                "dup_count": sum(1 for r in results if r["status"] == "duplicate"),
                "err_count": sum(1 for r in results if r["status"] == "error"),
                "form":      ExcelImportForm(),
            })
        return render(request, "books/book_import.html", {"form": form, "step": "upload"})

    if request.method == "POST" and step == "confirm":
        session_rows  = request.session.pop("import_preview", [])
        if not session_rows:
            messages.error(request, "Session expired. Please re-upload the file.")
            return redirect("books:import_books_excel")

        selected_rows = set(request.POST.getlist("selected_rows"))
        try:
            lib_code = _get_library_code(request.user)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("books:import_books_excel")
        library = getattr(request.user, "library", None)
        from subscriptions.features import check_library_quota
        created_count = updated_count = skipped_count = 0

        for r in session_rows:
            if str(r["row"]) not in selected_rows or r["status"] == "error":
                skipped_count += 1
                continue
            d = r["data"]
            try:
                total = max(int(d.get("total_copies") or 1), 1)
            except (TypeError, ValueError):
                total = 1

            ok_copies, err_copies = check_library_quota(library, "book_copies", total)
            if not ok_copies:
                messages.warning(request, err_copies)
                break

            title   = d.get("title", "")
            author  = d.get("author", "")
            edition = d.get("edition", "")

            existing = Book.objects.filter(owner=request.user, isbn=d["isbn"]).first()
            if not existing and edition:
                existing = _find_title_author_edition_duplicate(request.user, title, author, edition)
            if existing:
                with transaction.atomic():
                    create_book_copies(existing, lib_code, total)
                updated_count += 1
                continue

            ok_books, err_books = check_library_quota(library, "books", 1)
            if not ok_books:
                messages.warning(request, err_books)
                break

            cat = None
            if d.get("category_pk"):
                cat = Category.objects.filter(pk=d["category_pk"], owner=request.user).first()

            with transaction.atomic():
                if r["status"] == "duplicate":
                    book = Book.objects.filter(owner=request.user, isbn=d["isbn"]).first()
                    if book:
                        create_book_copies(book, lib_code, total)
                        updated_count += 1
                        continue

                price_val = d.get("price")
                book = Book.objects.create(
                    owner=request.user, isbn=d["isbn"],
                    title=title, author=author, category=cat,
                    publisher=d.get("publisher", ""),
                    publication_year=d.get("publication_year") or None,
                    language=d.get("language", ""), edition=edition,
                    shelf_location=d.get("shelf_location", ""),
                    total_copies=total,
                    available_copies=total,
                    description=d.get("description", ""),
                    price=price_val if price_val is not None else None,
                )
                create_book_copies(book, lib_code, total)
            created_count += 1

        parts = []
        if created_count: parts.append(f"{created_count} imported")
        if updated_count: parts.append(f"{updated_count} updated")
        if skipped_count: parts.append(f"{skipped_count} skipped")
        messages.success(request, " · ".join(parts) + ".")
        return redirect("books:book_list")

    return render(request, "books/book_import.html", {
        "form": __import__("books.forms", fromlist=["ExcelImportForm"]).ExcelImportForm(),
        "step": "upload",
    })


@_library_admin_required
def download_import_template(request):
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
        from openpyxl.worksheet.datavalidation import DataValidation
    except ImportError:
        messages.error(request, "openpyxl is not installed.")
        return redirect("books:import_books_excel")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Books"

    # "Available Copies" removed — it always equals Total Copies on import.
    # "Price (₹)" added.
    headers    = ["Title","Author","ISBN","Category","Publisher","Publication Year","Language","Edition","Total Copies","Price (₹)","Shelf Location","Description"]
    col_widths = [28, 22, 20, 18, 22, 16, 12, 14, 13, 12, 16, 36]

    HEADER_FILL = PatternFill("solid", fgColor="0A1628")
    REQ_FILL    = PatternFill("solid", fgColor="1E3A5F")   # brighter for required cols
    HEADER_FONT = Font(name="Arial", color="FFFFFF", bold=True, size=10)
    NOTE_FONT   = Font(name="Arial", italic=True, size=8, color="6B7280")
    NOTE_FILL   = PatternFill("solid", fgColor="F3F4F6")
    SAMPLE_FONT = Font(name="Arial", size=9, color="374151")
    SAMPLE_FILL = PatternFill("solid", fgColor="EFF6FF")
    CENTER      = Alignment(horizontal="center", vertical="center", wrap_text=True)
    THIN        = Side(style="thin", color="D1D5DB")
    BORDER      = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
    REQUIRED    = {"Title", "Author", "ISBN", "Total Copies"}

    # ── Row 1: headers ────────────────────────────────────────────────
    ws.append(headers)
    ws.row_dimensions[1].height = 26
    for ci, (h, w) in enumerate(zip(headers, col_widths), 1):
        cell = ws.cell(row=1, column=ci)
        cell.fill      = REQ_FILL if h in REQUIRED else HEADER_FILL
        cell.font      = HEADER_FONT
        cell.alignment = CENTER
        cell.border    = BORDER
        ws.column_dimensions[get_column_letter(ci)].width = w

    # ── Row 2: hint notes ─────────────────────────────────────────────
    notes = [
        "Required", "Required", "Required — unique per library",
        "e.g. Fiction", "e.g. Penguin", "e.g. 2020",
        "English / Bengali…", "e.g. 2nd",
        "Required — sets available copies", "e.g. 250.00",
        "e.g. A-shelf-3", "Optional summary",
    ]
    ws.append(notes)
    ws.row_dimensions[2].height = 18
    for ci, note in enumerate(notes, 1):
        cell = ws.cell(row=2, column=ci)
        cell.font      = NOTE_FONT
        cell.fill      = NOTE_FILL
        cell.alignment = CENTER
        cell.border    = BORDER

    # ── Row 3: sample data ────────────────────────────────────────────
    ws.append(["The Alchemist","Paulo Coelho","978-0062315007",
               "Fiction","HarperCollins",2014,"English","1st",5,350.00,"A-1",
               "A philosophical novel"])
    ws.row_dimensions[3].height = 18
    for ci in range(1, len(headers) + 1):
        cell = ws.cell(row=3, column=ci)
        cell.font      = SAMPLE_FONT
        cell.fill      = SAMPLE_FILL
        cell.alignment = CENTER
        cell.border    = BORDER

    # ── Data validation ───────────────────────────────────────────────
    lang_dv = DataValidation(
        type="list", formula1='"English,Bengali,Hindi,Sanskrit,Nepali"',
        allow_blank=True, showDropDown=False,
    )
    lang_dv.sqref = "G4:G1000"
    ws.add_data_validation(lang_dv)

    copies_dv = DataValidation(
        type="whole", operator="greaterThanOrEqual", formula1="1",
        allow_blank=True, showErrorMessage=True,
        errorTitle="Invalid", error="Total Copies must be a whole number ≥ 1.",
    )
    copies_dv.sqref = "I4:I1000"
    ws.add_data_validation(copies_dv)

    price_dv = DataValidation(
        type="decimal", operator="greaterThanOrEqual", formula1="0",
        allow_blank=True, showErrorMessage=True,
        errorTitle="Invalid", error="Price must be a positive number (e.g. 250.00).",
    )
    price_dv.sqref = "J4:J1000"
    ws.add_data_validation(price_dv)

    ws.freeze_panes = "A4"   # keep header + notes rows visible while scrolling

    buf = io.BytesIO()
    wb.save(buf); buf.seek(0)
    resp = HttpResponse(buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="book_import_template.xlsx"'
    return resp


# ─────────────────────────────────────────────────────────────
# Barcode & QR Code Labels PDF
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def book_labels_pdf(request, pk):
    """Download printable A4 Barcode + QR sticker labels for a book's physical copies."""
    from .label_generator import build_book_labels_pdf

    book = get_object_or_404(_user_books(request.user), pk=pk)
    copies = book.copies.select_related("book").order_by("copy_number", "copy_id")
    copy_id = (request.GET.get("copy_id") or "").strip()
    if copy_id:
        copies = copies.filter(copy_id=copy_id)

    library = getattr(request.user, "library", None)
    lib_name = getattr(library, "library_name", None) or "Dooars Granthika"

    try:
        pdf_bytes, filename = build_book_labels_pdf(
            copies,
            library_name=lib_name,
            filename_hint=f"book_{book.pk}_{copy_id}" if copy_id else f"book_{book.pk}",
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("books:book_detail", pk=pk)

    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


# ─────────────────────────────────────────────────────────────
# Annual Stock Verification / Shelf Audit
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def stock_audit_list(request):
    from .models import StockAudit, StockAuditItem

    if request.method == "POST":
        title = (request.POST.get("title") or "").strip() or f"Stock Audit — {date.today():%d %b %Y}"
        shelf = (request.POST.get("shelf_filter") or "").strip()
        cat_id = (request.POST.get("category_id") or "").strip()
        notes = (request.POST.get("notes") or "").strip()

        cat = Category.objects.filter(pk=cat_id, owner=request.user).first() if cat_id.isdigit() else None

        copies_qs = BookCopy.objects.filter(book__owner=request.user).select_related("book")
        if shelf:
            copies_qs = copies_qs.filter(book__shelf_location__icontains=shelf)
        if cat:
            copies_qs = copies_qs.filter(book__category=cat)

        copies = list(copies_qs)
        if not copies:
            messages.error(request, "No physical book copies match the selected audit scope.")
            return redirect("books:stock_audit_list")

        with transaction.atomic():
            audit = StockAudit.objects.create(
                owner=request.user,
                title=title,
                shelf_filter=shelf,
                category=cat,
                notes=notes,
            )
            items = []
            for cp in copies:
                is_borrowed = cp.status == BookCopy.Status.BORROWED
                items.append(StockAuditItem(
                    audit=audit,
                    book_copy=cp,
                    expected_status=cp.status,
                    verified=is_borrowed,
                    finding=(
                        StockAuditItem.FINDING_BORROWED_OK
                        if is_borrowed else StockAuditItem.FINDING_PENDING
                    ),
                ))
            StockAuditItem.objects.bulk_create(items)

        messages.success(request, f'Started "{audit.title}" with {len(items)} book copies.')
        return redirect("books:stock_audit_detail", pk=audit.pk)

    audits = StockAudit.objects.filter(owner=request.user).select_related("category")
    return render(request, "books/stock_audit_list.html", {
        "audits": audits,
        "categories": _user_categories(request.user),
    })


@_library_admin_required
def stock_audit_detail(request, pk):
    from .models import StockAudit, StockAuditItem

    audit = get_object_or_404(StockAudit.objects.select_related("category"), pk=pk, owner=request.user)
    items_qs = audit.items.select_related("book_copy", "book_copy__book", "book_copy__book__category")

    finding_filter = (request.GET.get("finding") or "").strip()
    if finding_filter:
        items_qs = items_qs.filter(finding=finding_filter)

    total = audit.items.count()
    verified = audit.items.filter(verified=True).count()
    pending = audit.items.filter(finding=StockAuditItem.FINDING_PENDING).count()
    missing = audit.items.filter(finding=StockAuditItem.FINDING_MISSING).count()
    borrowed = audit.items.filter(finding=StockAuditItem.FINDING_BORROWED_OK).count()
    pct = round((verified / total) * 100) if total else 0

    paginator = Paginator(items_qs, 50)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(request, "books/stock_audit_detail.html", {
        "audit": audit,
        "items": page_obj,
        "page_obj": page_obj,
        "total_items": total,
        "verified_count": verified,
        "pending_count": pending,
        "missing_count": missing,
        "borrowed_count": borrowed,
        "progress_pct": pct,
        "finding_filter": finding_filter,
    })


@_library_admin_required
@require_POST
def stock_audit_scan(request, pk):
    import json
    from django.http import JsonResponse
    from django.utils import timezone
    from .models import StockAudit, StockAuditItem

    audit = get_object_or_404(StockAudit, pk=pk, owner=request.user)
    if audit.status == StockAudit.STATUS_COMPLETED:
        return JsonResponse({"success": False, "message": "This audit is already completed."}, status=400)

    copy_id = ""
    finding = StockAuditItem.FINDING_PRESENT
    remarks = ""
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        copy_id = (body.get("copy_id") or "").strip()
        finding = (body.get("finding") or StockAuditItem.FINDING_PRESENT).strip()
        remarks = (body.get("remarks") or "").strip()
    except (ValueError, UnicodeDecodeError):
        copy_id = (request.POST.get("copy_id") or "").strip()
        finding = (request.POST.get("finding") or StockAuditItem.FINDING_PRESENT).strip()
        remarks = (request.POST.get("remarks") or "").strip()

    if not copy_id:
        return JsonResponse({"success": False, "message": "Enter or scan a Copy ID."}, status=400)

    if finding not in (StockAuditItem.FINDING_PRESENT, StockAuditItem.FINDING_DAMAGED, StockAuditItem.FINDING_MISSING):
        finding = StockAuditItem.FINDING_PRESENT

    item = (
        audit.items
        .select_related("book_copy", "book_copy__book")
        .filter(book_copy__copy_id__iexact=copy_id)
        .first()
    )
    if not item:
        return JsonResponse({
            "success": False,
            "message": f"Copy '{copy_id}' is not part of this audit scope.",
        }, status=404)

    item.verified = finding != StockAuditItem.FINDING_MISSING
    item.verified_at = timezone.now()
    item.finding = finding
    if remarks:
        item.remarks = remarks[:255]
    item.save(update_fields=["verified", "verified_at", "finding", "remarks"])

    total = audit.items.count()
    verified = audit.items.filter(verified=True).count()
    pending = audit.items.filter(finding=StockAuditItem.FINDING_PENDING).count()

    return JsonResponse({
        "success": True,
        "message": f"Verified {item.book_copy.copy_id} — {item.book_copy.book.title}",
        "copy_id": item.book_copy.copy_id,
        "finding": item.get_finding_display(),
        "total": total,
        "verified": verified,
        "pending": pending,
        "progress_pct": round((verified / total) * 100) if total else 0,
    })


@_library_admin_required
@require_POST
def stock_audit_complete(request, pk):
    from django.utils import timezone
    from .models import StockAudit, StockAuditItem

    audit = get_object_or_404(StockAudit, pk=pk, owner=request.user)
    if audit.status == StockAudit.STATUS_COMPLETED:
        messages.info(request, "This stock audit is already completed.")
        return redirect("books:stock_audit_detail", pk=pk)

    with transaction.atomic():
        unscanned = audit.items.filter(finding=StockAuditItem.FINDING_PENDING).update(
            finding=StockAuditItem.FINDING_MISSING,
            verified=False,
        )
        audit.status = StockAudit.STATUS_COMPLETED
        audit.completed_at = timezone.now()
        audit.save(update_fields=["status", "completed_at"])

    messages.success(
        request,
        f'Audit "{audit.title}" completed. {unscanned} unverified cop{"y" if unscanned == 1 else "ies"} marked Missing.',
    )
    return redirect("books:stock_audit_detail", pk=pk)


@_library_admin_required
def stock_audit_export(request, pk):
    import csv
    from core.security import safe_spreadsheet_cell, sanitize_filename
    from .models import StockAudit

    audit = get_object_or_404(StockAudit, pk=pk, owner=request.user)
    items = audit.items.select_related("book_copy", "book_copy__book")

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Copy ID", "Book Title", "Author", "ISBN", "Shelf Location", "Expected Status", "Finding", "Verified", "Verified At", "Remarks"])
    for it in items:
        b = it.book_copy.book
        writer.writerow([
            safe_spreadsheet_cell(it.book_copy.copy_id),
            safe_spreadsheet_cell(b.title),
            safe_spreadsheet_cell(b.author),
            safe_spreadsheet_cell(b.isbn),
            safe_spreadsheet_cell(b.shelf_location),
            safe_spreadsheet_cell(it.expected_status),
            safe_spreadsheet_cell(it.get_finding_display()),
            "Yes" if it.verified else "No",
            it.verified_at.strftime("%Y-%m-%d %H:%M") if it.verified_at else "",
            safe_spreadsheet_cell(it.remarks),
        ])

    filename = sanitize_filename(f"stock_audit_{audit.pk}.csv", default="stock_audit.csv")
    resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


@_library_admin_required
def acquisition_requests(request):
    """Admin view to manage BookAcquisitionRequests submitted via member portals."""
    from portal.models import BookAcquisitionRequest, PortalNotification
    from portal.services import create_portal_notification

    library = request.user.library
    if request.method == "POST":
        req_id = request.POST.get("request_id")
        new_status = (request.POST.get("status") or "").strip()
        admin_note = (request.POST.get("admin_note") or "").strip()[:500]
        valid_statuses = {c[0] for c in BookAcquisitionRequest.STATUS_CHOICES}

        req_obj = get_object_or_404(BookAcquisitionRequest, pk=req_id, library=library)
        if new_status in valid_statuses:
            req_obj.status = new_status
            req_obj.admin_note = admin_note
            req_obj.save(update_fields=["status", "admin_note", "updated_at"])
            try:
                create_portal_notification(
                    library=library,
                    member=req_obj.member,
                    title=f"Book Request Updated: {req_obj.title}",
                    message=f'Your request for "{req_obj.title}" is now: {req_obj.get_status_display()}.'
                            + (f" Note: {admin_note}" if admin_note else ""),
                    notif_type=PortalNotification.TYPE_GENERAL,
                    link_url="/portal/book-requests/",
                )
            except Exception:
                pass
            messages.success(request, f'Updated request for "{req_obj.title}".')
        return redirect("books:acquisition_requests")

    req_qs = BookAcquisitionRequest.objects.filter(library=library).select_related("member")
    status_filter = (request.GET.get("status") or "").strip()
    if status_filter:
        req_qs = req_qs.filter(status=status_filter)

    return render(request, "books/acquisition_requests.html", {
        "book_requests": req_qs,
        "status_filter": status_filter,
        "status_choices": BookAcquisitionRequest.STATUS_CHOICES,
    })


@_library_admin_required
def catalogue_labels_pdf(request):
    """Download printable A4 Barcode + QR sticker labels for filtered books."""
    from .label_generator import build_book_labels_pdf

    qs = _filter_books(_user_books(request.user), request)
    copies = (
        BookCopy.objects
        .filter(book__in=qs)
        .select_related("book")
        .order_by("book__title", "copy_number", "copy_id")[:210]
    )

    library = getattr(request.user, "library", None)
    lib_name = getattr(library, "library_name", None) or "Dooars Granthika"

    try:
        pdf_bytes, filename = build_book_labels_pdf(
            copies,
            library_name=lib_name,
            filename_hint="catalogue",
        )
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("books:book_list")

    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


# ─────────────────────────────────────────────────────────────
# Annual Stock Verification / Shelf Audit
# ─────────────────────────────────────────────────────────────

@_library_admin_required
def stock_audit_list(request):
    from .models import StockAudit, StockAuditItem

    if request.method == "POST":
        title = (request.POST.get("title") or "").strip() or f"Stock Audit — {date.today():%d %b %Y}"
        shelf = (request.POST.get("shelf_filter") or "").strip()
        cat_id = (request.POST.get("category_id") or "").strip()
        notes = (request.POST.get("notes") or "").strip()

        cat = Category.objects.filter(pk=cat_id, owner=request.user).first() if cat_id.isdigit() else None

        copies_qs = BookCopy.objects.filter(book__owner=request.user).select_related("book")
        if shelf:
            copies_qs = copies_qs.filter(book__shelf_location__icontains=shelf)
        if cat:
            copies_qs = copies_qs.filter(book__category=cat)

        copies = list(copies_qs)
        if not copies:
            messages.error(request, "No physical book copies match the selected audit scope.")
            return redirect("books:stock_audit_list")

        with transaction.atomic():
            audit = StockAudit.objects.create(
                owner=request.user,
                title=title,
                shelf_filter=shelf,
                category=cat,
                notes=notes,
            )
            items = []
            for cp in copies:
                is_borrowed = cp.status == BookCopy.Status.BORROWED
                items.append(StockAuditItem(
                    audit=audit,
                    book_copy=cp,
                    expected_status=cp.status,
                    verified=is_borrowed,
                    finding=(
                        StockAuditItem.FINDING_BORROWED_OK
                        if is_borrowed else StockAuditItem.FINDING_PENDING
                    ),
                ))
            StockAuditItem.objects.bulk_create(items)

        messages.success(request, f'Started "{audit.title}" with {len(items)} book copies.')
        return redirect("books:stock_audit_detail", pk=audit.pk)

    audits = StockAudit.objects.filter(owner=request.user).select_related("category")
    return render(request, "books/stock_audit_list.html", {
        "audits": audits,
        "categories": _user_categories(request.user),
    })


@_library_admin_required
def stock_audit_detail(request, pk):
    from .models import StockAudit, StockAuditItem

    audit = get_object_or_404(StockAudit.objects.select_related("category"), pk=pk, owner=request.user)
    items_qs = audit.items.select_related("book_copy", "book_copy__book", "book_copy__book__category")

    finding_filter = (request.GET.get("finding") or "").strip()
    if finding_filter:
        items_qs = items_qs.filter(finding=finding_filter)

    total = audit.items.count()
    verified = audit.items.filter(verified=True).count()
    pending = audit.items.filter(finding=StockAuditItem.FINDING_PENDING).count()
    missing = audit.items.filter(finding=StockAuditItem.FINDING_MISSING).count()
    borrowed = audit.items.filter(finding=StockAuditItem.FINDING_BORROWED_OK).count()
    pct = round((verified / total) * 100) if total else 0

    paginator = Paginator(items_qs, 50)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(request, "books/stock_audit_detail.html", {
        "audit": audit,
        "items": page_obj,
        "page_obj": page_obj,
        "total_items": total,
        "verified_count": verified,
        "pending_count": pending,
        "missing_count": missing,
        "borrowed_count": borrowed,
        "progress_pct": pct,
        "finding_filter": finding_filter,
    })


@_library_admin_required
@require_POST
def stock_audit_scan(request, pk):
    import json
    from django.http import JsonResponse
    from django.utils import timezone
    from .models import StockAudit, StockAuditItem

    audit = get_object_or_404(StockAudit, pk=pk, owner=request.user)
    if audit.status == StockAudit.STATUS_COMPLETED:
        return JsonResponse({"success": False, "message": "This audit is already completed."}, status=400)

    copy_id = ""
    finding = StockAuditItem.FINDING_PRESENT
    remarks = ""
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        copy_id = (body.get("copy_id") or "").strip()
        finding = (body.get("finding") or StockAuditItem.FINDING_PRESENT).strip()
        remarks = (body.get("remarks") or "").strip()
    except (ValueError, UnicodeDecodeError):
        copy_id = (request.POST.get("copy_id") or "").strip()
        finding = (request.POST.get("finding") or StockAuditItem.FINDING_PRESENT).strip()
        remarks = (request.POST.get("remarks") or "").strip()

    if not copy_id:
        return JsonResponse({"success": False, "message": "Enter or scan a Copy ID."}, status=400)

    if finding not in (StockAuditItem.FINDING_PRESENT, StockAuditItem.FINDING_DAMAGED, StockAuditItem.FINDING_MISSING):
        finding = StockAuditItem.FINDING_PRESENT

    item = (
        audit.items
        .select_related("book_copy", "book_copy__book")
        .filter(book_copy__copy_id__iexact=copy_id)
        .first()
    )
    if not item:
        return JsonResponse({
            "success": False,
            "message": f"Copy '{copy_id}' is not part of this audit scope.",
        }, status=404)

    item.verified = finding != StockAuditItem.FINDING_MISSING
    item.verified_at = timezone.now()
    item.finding = finding
    if remarks:
        item.remarks = remarks[:255]
    item.save(update_fields=["verified", "verified_at", "finding", "remarks"])

    total = audit.items.count()
    verified = audit.items.filter(verified=True).count()
    pending = audit.items.filter(finding=StockAuditItem.FINDING_PENDING).count()

    return JsonResponse({
        "success": True,
        "message": f"Verified {item.book_copy.copy_id} — {item.book_copy.book.title}",
        "copy_id": item.book_copy.copy_id,
        "finding": item.get_finding_display(),
        "total": total,
        "verified": verified,
        "pending": pending,
        "progress_pct": round((verified / total) * 100) if total else 0,
    })


@_library_admin_required
@require_POST
def stock_audit_complete(request, pk):
    from django.utils import timezone
    from .models import StockAudit, StockAuditItem

    audit = get_object_or_404(StockAudit, pk=pk, owner=request.user)
    if audit.status == StockAudit.STATUS_COMPLETED:
        messages.info(request, "This stock audit is already completed.")
        return redirect("books:stock_audit_detail", pk=pk)

    with transaction.atomic():
        unscanned = audit.items.filter(finding=StockAuditItem.FINDING_PENDING).update(
            finding=StockAuditItem.FINDING_MISSING,
            verified=False,
        )
        audit.status = StockAudit.STATUS_COMPLETED
        audit.completed_at = timezone.now()
        audit.save(update_fields=["status", "completed_at"])

    messages.success(
        request,
        f'Audit "{audit.title}" completed. {unscanned} unverified cop{"y" if unscanned == 1 else "ies"} marked Missing.',
    )
    return redirect("books:stock_audit_detail", pk=pk)


@_library_admin_required
def stock_audit_export(request, pk):
    import csv
    from core.security import safe_spreadsheet_cell, sanitize_filename
    from .models import StockAudit

    audit = get_object_or_404(StockAudit, pk=pk, owner=request.user)
    items = audit.items.select_related("book_copy", "book_copy__book")

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Copy ID", "Book Title", "Author", "ISBN", "Shelf Location", "Expected Status", "Finding", "Verified", "Verified At", "Remarks"])
    for it in items:
        b = it.book_copy.book
        writer.writerow([
            safe_spreadsheet_cell(it.book_copy.copy_id),
            safe_spreadsheet_cell(b.title),
            safe_spreadsheet_cell(b.author),
            safe_spreadsheet_cell(b.isbn),
            safe_spreadsheet_cell(b.shelf_location),
            safe_spreadsheet_cell(it.expected_status),
            safe_spreadsheet_cell(it.get_finding_display()),
            "Yes" if it.verified else "No",
            it.verified_at.strftime("%Y-%m-%d %H:%M") if it.verified_at else "",
            safe_spreadsheet_cell(it.remarks),
        ])

    filename = sanitize_filename(f"stock_audit_{audit.pk}.csv", default="stock_audit.csv")
    resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


@_library_admin_required
def acquisition_requests(request):
    """Admin view to manage BookAcquisitionRequests submitted via member portals."""
    from portal.models import BookAcquisitionRequest, PortalNotification
    from portal.services import create_portal_notification

    library = request.user.library
    if request.method == "POST":
        req_id = request.POST.get("request_id")
        new_status = (request.POST.get("status") or "").strip()
        admin_note = (request.POST.get("admin_note") or "").strip()[:500]
        valid_statuses = {c[0] for c in BookAcquisitionRequest.STATUS_CHOICES}

        req_obj = get_object_or_404(BookAcquisitionRequest, pk=req_id, library=library)
        if new_status in valid_statuses:
            req_obj.status = new_status
            req_obj.admin_note = admin_note
            req_obj.save(update_fields=["status", "admin_note", "updated_at"])
            try:
                create_portal_notification(
                    library=library,
                    member=req_obj.member,
                    title=f"Book Request Updated: {req_obj.title}",
                    message=f'Your request for "{req_obj.title}" is now: {req_obj.get_status_display()}.'
                            + (f" Note: {admin_note}" if admin_note else ""),
                    notif_type=PortalNotification.TYPE_GENERAL,
                    link_url="/portal/book-requests/",
                )
            except Exception:
                pass
            messages.success(request, f'Updated request for "{req_obj.title}".')
        return redirect("books:acquisition_requests")

    req_qs = BookAcquisitionRequest.objects.filter(library=library).select_related("member")
    status_filter = (request.GET.get("status") or "").strip()
    if status_filter:
        req_qs = req_qs.filter(status=status_filter)

    return render(request, "books/acquisition_requests.html", {
        "book_requests": req_qs,
        "status_filter": status_filter,
        "status_choices": BookAcquisitionRequest.STATUS_CHOICES,
    })