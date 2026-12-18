// Custom Work Module Sample
(function(){
  window.registerCustomWork && window.registerCustomWork({
    slug: 'sample_work',
    title: 'Sample Custom Work',
    render: function(container) {
      container.innerHTML = '<p style="color:#94a3b8;font-size:13px;">Custom work module loaded.</p>';
    }
  });
})();
