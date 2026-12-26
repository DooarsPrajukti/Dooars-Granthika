from django.urls import path
from . import views

app_name = "books"

urlpatterns = [
    # ── CRUD ──────────────────────────────────────────────────
    path("",                  views.book_list,   name="book_list"),
    path("<int:pk>/",         views.book_detail, name="book_detail"),
    path("add/",              views.book_create, name="book_create"),
    path("<int:pk>/edit/",    views.book_update, name="book_update"),
    path("<int:pk>/delete/",  views.book_delete, name="book_delete"),

    # ── Dashboard & export ────────────────────────────────────
    path("stock/",            views.stock_dashboard,      name="stock_dashboard"),
    path("export/",           views.export_books,         name="export_books"),
    path("export/excel/",     views.export_books_excel,   name="export_books_excel"),
    path("stock/update/",     views.update_stock,         name="update_stock"),

    # ── Cover image (blob served from DB) ─────────────────────
    path("<int:pk>/cover/",   views.book_cover,           name="book_cover"),

    # ── Import ────────────────────────────────────────────────
    path("import/",           views.import_books_excel,       name="import_books_excel"),
    path("import/template/",  views.download_import_template, name="download_import_template"),

    # ── Physical copy borrow / return & labels ────────────────
    path("copies/borrow/",    views.borrow_copy,           name="borrow_copy"),
    path("copies/return/",    views.return_copy,           name="return_copy"),
    path("<int:pk>/labels/preview/", views.book_labels_preview, name="book_labels_preview"),
    path("<int:pk>/labels/",         views.book_labels_pdf,     name="book_labels_pdf"),
    path("labels/preview/",          views.catalogue_labels_preview, name="catalogue_labels_preview"),
    path("labels/",                  views.catalogue_labels_pdf,     name="catalogue_labels_pdf"),

    # ── Annual Stock Verification / Shelf Audit ───────────────
    path("audits/",                       views.stock_audit_list,     name="stock_audit_list"),
    path("audits/<int:pk>/",              views.stock_audit_detail,   name="stock_audit_detail"),
    path("audits/<int:pk>/scan/",         views.stock_audit_scan,     name="stock_audit_scan"),
    path("audits/<int:pk>/complete/",     views.stock_audit_complete, name="stock_audit_complete"),
    path("audits/<int:pk>/export/",       views.stock_audit_export,   name="stock_audit_export"),

    # ── Member Book Acquisition Requests ──────────────────────
    path("requests/",                     views.acquisition_requests, name="acquisition_requests"),
]
