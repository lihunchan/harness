/* 一个小而安全的 Markdown 渲染器（无依赖）。
 *
 * 安全约定：所有原始文本都先做 HTML 转义，只输出这里生成的标签；
 * 链接只允许 http / https / mailto；图片不自动加载（渲染成普通链接），
 * 避免模型输出里的图片地址被用来向外部发请求。
 */
(function () {
  'use strict';

  function esc(text) {
    return String(text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function safeUrl(url) {
    url = String(url).trim();
    return /^(https?:\/\/|mailto:)/i.test(url) ? url : null;
  }

  function linkHtml(url, label) {
    return '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + label + '</a>';
  }

  // ---------------------------------------------------------------- 行内
  function inline(src) {
    var stash = [];
    function keep(html) {
      stash.push(html);
      return '\u0000' + (stash.length - 1) + '\u0000';
    }

    // 行内代码先拿走，里面的内容不再做任何处理
    src = src.replace(/(`+)([\s\S]*?[^`])\1(?!`)/g, function (all, ticks, code) {
      return keep('<code>' + esc(code.replace(/^ (.+) $/, '$1')) + '</code>');
    });

    // 图片：不加载，显示成链接
    src = src.replace(/!\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+"[^"]*")?\s*\)/g, function (all, alt, url) {
      var safe = safeUrl(url);
      return safe ? keep(linkHtml(safe, '🖼 ' + esc(alt || '图片'))) : all;
    });

    // [文字](链接)
    src = src.replace(/\[([^\]\n]+)\]\(\s*([^)\s]+)(?:\s+"[^"]*")?\s*\)/g, function (all, label, url) {
      var safe = safeUrl(url);
      return safe ? keep(linkHtml(safe, inlineBasic(label))) : all;
    });

    // 裸链接
    src = src.replace(/(https?:\/\/[^\s<>"'`）】，。；、]+[^\s<>"'`）】，。；、.,;:!?)\]])/g, function (url) {
      return keep(linkHtml(url, esc(url)));
    });

    return inlineBasic(src).replace(/\u0000(\d+)\u0000/g, function (all, index) {
      return stash[Number(index)];
    });
  }

  function inlineBasic(src) {
    var out = esc(src);
    out = out.replace(/\*\*([^\s*](?:[^*]*[^\s*])?)\*\*/g, '<strong>$1</strong>');
    out = out.replace(/(^|[^\w*])\*([^\s*](?:[^*]*[^\s*])?)\*(?![\w*])/g, '$1<em>$2</em>');
    out = out.replace(/(^|[^\w_])_([^\s_](?:[^_]*[^\s_])?)_(?![\w_])/g, '$1<em>$2</em>');
    out = out.replace(/~~([^~]+)~~/g, '<del>$1</del>');
    return out;
  }

  // ---------------------------------------------------------------- 块级
  var RE_FENCE = /^\s{0,3}(```+|~~~+)\s*([\w+#.-]*)\s*$/;
  var RE_HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  var RE_HR = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
  var RE_ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
  var RE_QUOTE = /^\s{0,3}>\s?(.*)$/;

  function isTableSep(line) {
    return /\|/.test(line) && /-/.test(line) && /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$/.test(line);
  }

  function splitRow(line) {
    var text = line.trim();
    if (text.charAt(0) === '|') text = text.slice(1);
    if (text.charAt(text.length - 1) === '|' && text.charAt(text.length - 2) !== '\\') text = text.slice(0, -1);
    return text.split(/(?<!\\)\|/).map(function (cell) { return cell.trim().replace(/\\\|/g, '|'); });
  }

  function indentOf(line) {
    return /^\s*/.exec(line)[0].replace(/\t/g, '    ').length;
  }

  function startsBlock(line) {
    return RE_FENCE.test(line) || RE_HEADING.test(line) || RE_HR.test(line) ||
      RE_ITEM.test(line) || RE_QUOTE.test(line);
  }

  function renderList(lines, start) {
    var first = RE_ITEM.exec(lines[start]);
    var base = indentOf(lines[start]);
    var ordered = /\d/.test(first[2]);
    var begin = ordered ? parseInt(first[2], 10) : 1;
    var items = [];
    var current = null;
    var i = start;

    while (i < lines.length) {
      var line = lines[i];
      var item = RE_ITEM.exec(line);
      if (item && indentOf(line) === base && /\d/.test(item[2]) === ordered) {
        current = [item[3]];
        items.push(current);
        i++;
        continue;
      }
      if (line.trim() === '') {
        var j = i + 1;
        while (j < lines.length && lines[j].trim() === '') j++;
        if (j < lines.length && current) {
          var next = RE_ITEM.exec(lines[j]);
          var deeper = indentOf(lines[j]) > base;
          var sibling = next && indentOf(lines[j]) === base && /\d/.test(next[2]) === ordered;
          if (deeper || sibling) {
            if (deeper) current.push('');
            i = j;
            continue;
          }
        }
        break;
      }
      if (current && indentOf(line) > base) {
        // 缩进更深的内容（续行或嵌套列表）归当前这一项
        var cut = Math.min(indentOf(line), base + 2);
        current.push(line.replace(/\t/g, '    ').slice(cut));
        i++;
        continue;
      }
      if (current && !startsBlock(line)) {
        current.push(line.trim());   // 懒续行
        i++;
        continue;
      }
      break;
    }

    var html = items.map(function (parts) {
      var head = parts[0];
      var box = /^\[([ xX])\]\s+(.*)$/.exec(head);
      var prefix = '';
      if (box) {
        prefix = '<span class="task">' + (box[1] === ' ' ? '☐' : '☑') + '</span> ';
        head = box[2];
      }
      if (parts.length === 1) return '<li>' + prefix + inline(head) + '</li>';
      var inner = render([head].concat(parts.slice(1)).join('\n'));
      inner = inner.replace(/^<p>([\s\S]*?)<\/p>/, '$1');
      return '<li>' + prefix + inner + '</li>';
    }).join('');

    var tag = ordered ? 'ol' : 'ul';
    var attrs = ordered && begin !== 1 ? ' start="' + begin + '"' : '';
    return { html: '<' + tag + attrs + '>' + html + '</' + tag + '>', next: i };
  }

  function render(src) {
    var lines = String(src == null ? '' : src).replace(/\r\n?/g, '\n').split('\n');
    var out = [];
    var i = 0;

    while (i < lines.length) {
      var line = lines[i];
      if (line.trim() === '') { i++; continue; }

      var fence = RE_FENCE.exec(line);
      if (fence) {
        var marker = fence[1];
        var lang = fence[2] || '';
        var body = [];
        i++;
        while (i < lines.length) {
          var close = /^\s{0,3}(```+|~~~+)\s*$/.exec(lines[i]);
          if (close && close[1].charAt(0) === marker.charAt(0) && close[1].length >= marker.length) break;
          body.push(lines[i]);
          i++;
        }
        i++;   // 跳过结束标记（流式输出中途可能还没有结束标记，这时一直取到末尾）
        out.push('<pre' + (lang ? ' data-lang="' + esc(lang) + '"' : '') + '><code>' +
          esc(body.join('\n')) + '</code></pre>');
        continue;
      }

      var heading = RE_HEADING.exec(line);
      if (heading) {
        var level = heading[1].length;
        out.push('<h' + level + '>' + inline(heading[2]) + '</h' + level + '>');
        i++;
        continue;
      }

      if (RE_HR.test(line)) { out.push('<hr>'); i++; continue; }

      if (RE_QUOTE.test(line)) {
        var quoted = [];
        while (i < lines.length && (RE_QUOTE.test(lines[i]) ||
               (lines[i].trim() !== '' && quoted.length && !startsBlock(lines[i])))) {
          var q = RE_QUOTE.exec(lines[i]);
          quoted.push(q ? q[1] : lines[i]);
          i++;
        }
        out.push('<blockquote>' + render(quoted.join('\n')) + '</blockquote>');
        continue;
      }

      if (RE_ITEM.test(line)) {
        var list = renderList(lines, i);
        out.push(list.html);
        i = list.next;
        continue;
      }

      if (/\|/.test(line) && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        var header = splitRow(line);
        var aligns = splitRow(lines[i + 1]).map(function (cell) {
          var left = cell.charAt(0) === ':';
          var right = cell.charAt(cell.length - 1) === ':';
          return left && right ? 'center' : right ? 'right' : '';
        });
        i += 2;
        var rows = [];
        while (i < lines.length && lines[i].trim() !== '' && /\|/.test(lines[i])) {
          rows.push(splitRow(lines[i]));
          i++;
        }
        var cellHtml = function (tag, text, index) {
          var cls = aligns[index] ? ' class="al-' + aligns[index] + '"' : '';
          return '<' + tag + cls + '>' + inline(text == null ? '' : text) + '</' + tag + '>';
        };
        var table = '<div class="table-wrap"><table><thead><tr>' +
          header.map(function (c, n) { return cellHtml('th', c, n); }).join('') +
          '</tr></thead><tbody>' +
          rows.map(function (row) {
            return '<tr>' + header.map(function (_, n) { return cellHtml('td', row[n], n); }).join('') + '</tr>';
          }).join('') + '</tbody></table></div>';
        out.push(table);
        continue;
      }

      var para = [];
      while (i < lines.length && lines[i].trim() !== '' && !(para.length && startsBlock(lines[i])) &&
             !(para.length && /\|/.test(lines[i]) && i + 1 < lines.length && isTableSep(lines[i + 1]))) {
        para.push(lines[i].trim());
        i++;
      }
      out.push('<p>' + para.map(inline).join('<br>') + '</p>');
    }
    return out.join('\n');
  }

  window.renderMarkdown = render;
  window.escapeHtml = esc;
})();
