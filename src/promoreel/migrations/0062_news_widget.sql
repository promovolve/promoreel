-- News is a widget of its own (a headline and its description), no longer a ticker under the weather.
alter table playlist drop constraint playlist_widget_check;
update playlist set widget = 'news' where widget = 'weather_news';
alter table playlist add constraint playlist_widget_check check (widget in ('weather', 'news'));
