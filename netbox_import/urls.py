from django.urls import include, path

from utilities.urls import get_model_urls

from . import views

APP = 'netbox_import'

urlpatterns = [
    # The steps are below New Import, so that the menu keeps it highlighted.
    path('new/', views.NewImportView.as_view(), name='import_new'),
    path('template/', views.TemplateView.as_view(), name='template'),
    path('imports/', include(get_model_urls(APP, 'import', detail=False))),
    path('imports/<int:pk>/', include(get_model_urls(APP, 'import'))),
    path('new/<int:pk>/file/', views.FileView.as_view(), name='import_file'),
    path('new/<int:pk>/sheet/', views.SheetView.as_view(), name='import_sheet'),
    path('new/<int:pk>/columns/', views.ColumnsView.as_view(), name='import_columns'),
    path('new/<int:pk>/constant/', views.ConstantView.as_view(), name='import_constant'),
    path('new/<int:pk>/check/', views.CheckView.as_view(), name='import_check'),
    path('new/<int:pk>/check/again/', views.CheckAgainView.as_view(), name='import_check_again'),
    path('new/<int:pk>/panel/', views.PanelView.as_view(), name='import_panel'),
    path('new/<int:pk>/prefix/', views.PrefixView.as_view(), name='import_prefix'),
    path('new/<int:pk>/fix/', views.FixView.as_view(), name='import_fix'),
    path('new/<int:pk>/rows/', views.EditRowsView.as_view(), name='import_rows'),
    path('new/<int:pk>/rows/<int:number>/', views.RowView.as_view(), name='import_row'),
    path('new/<int:pk>/problems/', views.ProblemRowsView.as_view(), name='import_problems'),
    path('new/<int:pk>/run/', views.RunView.as_view(), name='import_run'),
    path('new/<int:pk>/reopen/', views.ReopenView.as_view(), name='import_reopen'),
    path('new/<int:pk>/undo/', views.UndoView.as_view(), name='import_undo'),
    path('new/<int:pk>/progress/', views.ProgressView.as_view(), name='import_progress'),
    path('matches/', include(get_model_urls(APP, 'savedmatch', detail=False))),
    path('matches/<int:pk>/', include(get_model_urls(APP, 'savedmatch'))),
]
